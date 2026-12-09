# -*- coding: utf-8 -*-
"""畸形字节流对抗编解码台 · 压缩层解压。"""
from __future__ import annotations
from typing import Any
from db import audit, connect, now_iso, write_txn
from services.policy import validate_status
from services.stream_gate import BAD_STATUS, guard_note

# 解压区只认可推进现行帧；其余一律归影子，不得标齐套可解压。
ADVANCE_OK = ("正式", "已完成", "已封", "已签发")
# 解压作业自身在这些状态时视为“已亮可解压”，影子态升级一律拒绝。
ADVANCE_GOOD = ("已完成", "已封", "已签发", "试用")


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM inflate_job ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM inflate_job WHERE id=?", (item_id,)).fetchone()
    return dict(r) if r else None


def _frame_edge(conn, frame_no: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM frame_parse WHERE frame_no=? ORDER BY id DESC LIMIT 1",
        (frame_no,),
    ).fetchone()
    if not row:
        raise ValueError("帧边不存在|影子入帧：帧单号 " + str(frame_no))
    row = dict(row)
    if str(row.get("status") or "") not in ADVANCE_OK:
        raise ValueError(
            "影子入帧：帧边为" + str(row.get("status")) + "，不可挂解压 · " + guard_note(str(row.get("note") or ""), "拒入解压")
        )
    sample = conn.execute(
        "SELECT * FROM sample_inbound WHERE sample_tag=? ORDER BY id DESC LIMIT 1",
        (row.get("sample_tag"),),
    ).fetchone()
    if sample and str(dict(sample).get("status") or "") in BAD_STATUS:
        raise ValueError("影子入帧：样本头为" + str(dict(sample).get("status")) + " · 拒入解压")
    return row


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("status", "草稿")
    data.setdefault("note", "")
    for key in ['job_no', 'frame_no', 'algo', 'ratio']:
        if data.get(key) in (None, ""):
            raise ValueError(f"{key}不能为空")
    if "algo" in data and "algo" != "fixture_path":
        try:
            if data["algo"] not in ("", None):
                data["algo"] = float(data["algo"])
        except (TypeError, ValueError):
            pass
    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()
    data["actor"] = actor or "system"
    cols = ['job_no', 'frame_no', 'algo', 'ratio', 'status', 'note', 'actor', 'created_at', 'updated_at']
    values = [data.get(c) for c in cols]
    ph = ", ".join("?" for _ in cols)
    with write_txn() as conn:
        _frame_edge(conn, str(data.get("frame_no")))
        cur = conn.execute(
            "INSERT INTO inflate_job (" + ", ".join(cols) + ") VALUES (" + ph + ")",
            values,
        )
        item_id = int(cur.lastrowid)
        row = conn.execute("SELECT * FROM inflate_job WHERE id=?", (item_id,)).fetchone()
    item = dict(row) if row else None
    if not item:
        raise ValueError("写入后读取失败")
    audit("inflate_job", item_id, "create", "压缩层解压写入", actor)
    return item


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    validate_status("inflate_job", status)
    with write_txn() as conn:
        old = conn.execute("SELECT * FROM inflate_job WHERE id=?", (item_id,)).fetchone()
        if not old:
            raise ValueError("记录不存在")
        old = dict(old)
        if str(old.get("status")) not in ADVANCE_GOOD and status in ADVANCE_GOOD:
            raise ValueError("影子入帧不可解压：帧边已熄灯，拒推压")
        conn.execute(
            "UPDATE inflate_job SET status=?, updated_at=? WHERE id=?",
            (status, now_iso(), item_id),
        )
        row = conn.execute("SELECT * FROM inflate_job WHERE id=?", (item_id,)).fetchone()
    item = dict(row) if row else None
    if not item:
        raise ValueError("记录不存在")
    audit("inflate_job", item_id, "status", str(old.get("status")) + " -> " + status, actor)
    return item


def reconcile_jobs(rows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """解压进度对账：影子入帧不得渲成可解压齐套灯。三面共用同一口径。"""
    if rows is None:
        rows = list_items(500)
    frame_state: dict[str, tuple[str, str]] = {}
    with connect() as conn:
        frames = conn.execute("SELECT frame_no, sample_tag, status FROM frame_parse").fetchall()
        samples = conn.execute("SELECT sample_tag, status FROM sample_inbound").fetchall()
    sample_bad = {dict(s)["sample_tag"]: str(dict(s)["status"]) for s in samples}
    for f in frames:
        f = dict(f)
        frame_state[str(f["frame_no"])] = (str(f["status"]), sample_bad.get(str(f["sample_tag"]), ""))

    ok_jobs: list[dict[str, Any]] = []
    shadow_jobs: list[dict[str, Any]] = []
    for j in rows:
        fno = str(j.get("frame_no") or "")
        fstat, sstat = frame_state.get(fno, ("缺帧", ""))
        if fno not in frame_state:
            shadow_jobs.append({**j, "shadow_reason": "帧边不存在|影子入帧"})
        elif fstat not in ADVANCE_OK:
            shadow_jobs.append({**j, "shadow_reason": "帧边" + fstat + "熄灯"})
        elif sstat in BAD_STATUS:
            shadow_jobs.append({**j, "shadow_reason": "样本头" + sstat})
        else:
            ok_jobs.append(j)
    return {
        "decompressible": {"ok": True, "jobs": ok_jobs},
        "shadow_blocked": {"ok": bool(shadow_jobs), "jobs": shadow_jobs},
    }


def summarize() -> dict[str, Any]:
    rows = list_items(500)
    by: dict[str, int] = {}
    for r in rows:
        st = str(r.get("status") or "未知")
        by[st] = by.get(st, 0) + 1
    recon = reconcile_jobs(rows)
    return {
        "title": "压缩层解压",
        "total": len(rows),
        "by_status": by,
        "decompressible": recon["decompressible"],
        "shadow_blocked": recon["shadow_blocked"],
    }


def page_bundle() -> dict[str, Any]:
    return {
        "service": "inflate_svc",
        "title": "压缩层解压",
        "table": "inflate_job",
        "summary": summarize(),
        "note": "压缩层解压写口服务本工序；下游联读走 mal_gate。",
        "key_field": "job_no",
    }

def infl_check_01() -> str:
    """值班核对 1：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对1|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_02() -> str:
    """值班核对 2：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对2|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_03() -> str:
    """值班核对 3：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对3|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_04() -> str:
    """值班核对 4：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对4|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_05() -> str:
    """值班核对 5：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对5|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_06() -> str:
    """值班核对 6：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对6|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_07() -> str:
    """值班核对 7：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对7|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_08() -> str:
    """值班核对 8：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对8|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_09() -> str:
    """值班核对 9：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对9|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_10() -> str:
    """值班核对 10：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对10|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_11() -> str:
    """值班核对 11：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对11|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_12() -> str:
    """值班核对 12：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对12|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_13() -> str:
    """值班核对 13：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对13|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_14() -> str:
    """值班核对 14：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对14|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_15() -> str:
    """值班核对 15：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对15|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_16() -> str:
    """值班核对 16：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对16|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_17() -> str:
    """值班核对 17：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对17|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_18() -> str:
    """值班核对 18：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对18|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_19() -> str:
    """值班核对 19：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对19|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_20() -> str:
    """值班核对 20：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对20|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_21() -> str:
    """值班核对 21：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对21|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_22() -> str:
    """值班核对 22：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对22|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_23() -> str:
    """值班核对 23：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对23|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_24() -> str:
    """值班核对 24：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对24|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def infl_check_25() -> str:
    """值班核对 25：压缩层解压与编解码链对照。"""
    s = summarize()
    return "压缩层解压|核对25|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))


def infl_bundle() -> list[str]:
    return [fn() for fn in [infl_check_01, infl_check_02, infl_check_03, infl_check_04, infl_check_05, infl_check_06, infl_check_07, infl_check_08, infl_check_09, infl_check_10, infl_check_11, infl_check_12, infl_check_13, infl_check_14, infl_check_15, infl_check_16, infl_check_17, infl_check_18, infl_check_19, infl_check_20, infl_check_21, infl_check_22, infl_check_23, infl_check_24, infl_check_25]]

