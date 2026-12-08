# -*- coding: utf-8 -*-
"""畸形字节流对抗编解码台 · 压缩层解压。"""
from __future__ import annotations
import sqlite3
from typing import Any
from db import audit, connect, now_iso
from services.policy import validate_status
from services.stream_gate import (
    BAD_STATUSES,
    bad_head_rejects,
    edge_lock,
    formal_frame_keys,
    sample_rows,
    stream_switch_indicator,
    write_txn,
)


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM inflate_job ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM inflate_job WHERE id=?", (item_id,)).fetchone()
    return dict(r) if r else None


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("status", "草稿")
    data.setdefault("note", "")
    for key in ['job_no', 'frame_no', 'algo', 'ratio']:
        if data.get(key) in (None, ""):
            raise ValueError(f"{key}不能为空")
    job_no = str(data["job_no"]).strip()
    frame_no = str(data["frame_no"]).strip()
    algo = str(data["algo"]).strip()
    status = str(data["status"]).strip()
    validate_status("inflate_job", status)
    try:
        ratio = float(data["ratio"])
    except (TypeError, ValueError):
        raise ValueError("ratio须为数值")
    ts = now_iso()
    try:
        # 解压写口同拒:只认正帧集合,影子入帧不得当正式边
        with edge_lock("inflate:" + frame_no):
            with write_txn() as conn:
                fr = conn.execute(
                    "SELECT f.frame_no AS frame_no, f.status AS frame_status, s.status AS sample_status"
                    " FROM frame_parse f JOIN sample_inbound s ON s.sample_tag = f.sample_tag"
                    " WHERE f.frame_no = ?",
                    (frame_no,),
                ).fetchone()
                if not fr:
                    raise ValueError(f"帧边不存在:{frame_no}(解压单须挂靠正式帧边)")
                if fr["frame_status"] != "正式" or fr["sample_status"] in BAD_STATUSES:
                    raise ValueError(
                        f"影子入帧不得挂靠解压:帧{frame_no}状态={fr['frame_status']},样本状态={fr['sample_status']}")
                if conn.execute("SELECT 1 FROM inflate_job WHERE job_no=?", (job_no,)).fetchone():
                    raise ValueError(f"解压单号撞键:{job_no}已存在")
                cur = conn.execute(
                    "INSERT INTO inflate_job(job_no, frame_no, algo, ratio, status, note, actor, created_at, updated_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (job_no, frame_no, algo, ratio, status,
                     str(data.get("note") or ""), actor or "system", ts, ts),
                )
                item_id = int(cur.lastrowid)
    except ValueError as e:
        audit("inflate_job", 0, "reject", str(e), actor)
        raise
    except sqlite3.IntegrityError as e:
        audit("inflate_job", 0, "reject", "撞键:" + str(e), actor)
        raise ValueError(f"解压写入撞键:{e}")
    audit("inflate_job", item_id, "create", "压缩层解压写入 status=" + status, actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    validate_status("inflate_job", status)
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    with connect() as conn:
        conn.execute(
            "UPDATE inflate_job SET status=?, updated_at=? WHERE id=?",
            (status, now_iso(), item_id),
        )
        conn.commit()
    audit("inflate_job", item_id, "status", str(old.get("status")) + " -> " + status, actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("记录不存在")
    return item


def summarize() -> dict[str, Any]:
    """解压进度策略区对账:可解压齐套只数正帧集合,影子入帧一律阻断,不留假绿。"""
    rows = list_items(500)
    by: dict[str, int] = {}
    for r in rows:
        st = str(r.get("status") or "未知")
        by[st] = by.get(st, 0) + 1
    formal = formal_frame_keys()
    decomp: list[dict[str, Any]] = []
    shadow: list[dict[str, Any]] = []
    for r in rows:
        entry = {"job_no": r.get("job_no"), "frame_no": r.get("frame_no")}
        if str(r.get("frame_no")) in formal:
            decomp.append(entry)
        else:
            entry["reason"] = "影子入帧:不在正帧集合,对账阻断"
            shadow.append(entry)
    srows = sample_rows(500)
    return {
        "title": "压缩层解压",
        "total": len(rows),
        "by_status": by,
        "decompressible": {"count": len(decomp), "jobs": decomp},
        "shadow_blocked": {"count": len(shadow), "jobs": shadow},
        "formal_frame_count": len(formal),
        "bad_head_rejects": bad_head_rejects(srows),
        "stream_switch": stream_switch_indicator(srows),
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

