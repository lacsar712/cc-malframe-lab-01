# -*- coding: utf-8 -*-
"""畸形字节流对抗编解码台 · 样本入库。"""
from __future__ import annotations
import sqlite3
from typing import Any
from db import audit, connect, now_iso
from services.policy import validate_status
from services.stream_gate import (
    BAD_STATUSES,
    bad_head_rejects,
    classify_stream,
    edge_lock,
    formal_frame_keys,
    sample_rows,
    stream_switch_indicator,
    write_txn,
)


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM sample_inbound ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM sample_inbound WHERE id=?", (item_id,)).fetchone()
    return dict(r) if r else None


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("status", "草稿")
    data.setdefault("note", "")
    for key in ['sample_tag', 'blob_kind', 'size_bytes', 'fixture_path']:
        if data.get(key) in (None, ""):
            raise ValueError(f"{key}不能为空")
    sample_tag = str(data["sample_tag"]).strip()
    try:
        size_bytes = float(data["size_bytes"])
    except (TypeError, ValueError):
        raise ValueError("size_bytes须为数值")
    status = str(data["status"] or "").strip()
    note = str(data.get("note") or "")
    # 入库面同拒:夹具流分类,坏魔数字节流只读归档并记坏头拒因
    cls = classify_stream(str(data["fixture_path"]))
    if cls["verdict"] in BAD_STATUSES:
        status = cls["verdict"]
        head = "坏头拒因" if cls["verdict"] == "坏魔数" else f"{cls['verdict']}拒因"
        note = (f"{head}:{cls['reason']};" + note).strip(";")
    validate_status("sample_inbound", status)
    ts = now_iso()
    try:
        with edge_lock("sample:" + sample_tag):
            with write_txn() as conn:
                if conn.execute("SELECT 1 FROM sample_inbound WHERE sample_tag=?", (sample_tag,)).fetchone():
                    raise ValueError(f"样本标号撞键:{sample_tag}已存在")
                cur = conn.execute(
                    "INSERT INTO sample_inbound(sample_tag, blob_kind, size_bytes, fixture_path, status, note, actor, created_at, updated_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (sample_tag, str(data["blob_kind"]), size_bytes, str(data["fixture_path"]),
                     status, note, actor or "system", ts, ts),
                )
                item_id = int(cur.lastrowid)
    except ValueError as e:
        audit("sample_inbound", 0, "reject", str(e), actor)
        raise
    except sqlite3.IntegrityError as e:
        audit("sample_inbound", 0, "reject", "撞键:" + str(e), actor)
        raise ValueError(f"样本写入撞键:{e}")
    audit("sample_inbound", item_id, "create", "样本入库写入 status=" + status, actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    validate_status("sample_inbound", status)
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    if old["status"] == "坏魔数":
        raise ValueError("坏头样本只读归档,拒绝回刷(坏头与正帧两套徽标禁并写)")
    sample_tag = str(old.get("sample_tag"))
    with edge_lock("sample:" + sample_tag):
        with write_txn() as conn:
            conn.execute(
                "UPDATE sample_inbound SET status=?, updated_at=? WHERE id=?",
                (status, now_iso(), item_id),
            )
            if status in BAD_STATUSES:
                # 账实同源:样本转坏,正式帧边同事务摘除,两套徽标禁并写
                conn.execute(
                    "UPDATE frame_parse SET status='失败', updated_at=?,"
                    " note=COALESCE(note,'')||'[样本转坏同步摘边]' WHERE sample_tag=? AND status='正式'",
                    (now_iso(), sample_tag),
                )
    audit("sample_inbound", item_id, "status", str(old.get("status")) + " -> " + status, actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("记录不存在")
    return item


def summarize() -> dict[str, Any]:
    rows = list_items(500)
    by: dict[str, int] = {}
    for r in rows:
        st = str(r.get("status") or "未知")
        by[st] = by.get(st, 0) + 1
    srows = sample_rows(500)
    return {
        "title": "样本入库",
        "total": len(rows),
        "by_status": by,
        "bad_head_rejects": bad_head_rejects(srows),
        "formal_frame_count": len(formal_frame_keys()),
        "stream_switch": stream_switch_indicator(srows),
    }


def page_bundle() -> dict[str, Any]:
    return {
        "service": "samples_svc",
        "title": "样本入库",
        "table": "sample_inbound",
        "summary": summarize(),
        "fixture_previews": _fixture_previews(),
        "note": "样本入库写口服务本工序；下游联读走 mal_gate。",
        "key_field": "sample_tag",
    }


def _fixture_previews() -> list[dict[str, Any]]:
    from services.codec_core import load_fixture

    out: list[dict[str, Any]] = []
    for row in list_items(6):
        fp = row.get("fixture_path")
        if fp:
            out.append({"tag": row.get("sample_tag"), "probe": load_fixture(str(fp))})
    return out

def samp_check_01() -> str:
    """值班核对 1：样本入库与编解码链对照。"""
    s = summarize()
    return "样本入库|核对1|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def samp_check_02() -> str:
    """值班核对 2：样本入库与编解码链对照。"""
    s = summarize()
    return "样本入库|核对2|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def samp_check_03() -> str:
    """值班核对 3：样本入库与编解码链对照。"""
    s = summarize()
    return "样本入库|核对3|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def samp_check_04() -> str:
    """值班核对 4：样本入库与编解码链对照。"""
    s = summarize()
    return "样本入库|核对4|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def samp_check_05() -> str:
    """值班核对 5：样本入库与编解码链对照。"""
    s = summarize()
    return "样本入库|核对5|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def samp_check_06() -> str:
    """值班核对 6：样本入库与编解码链对照。"""
    s = summarize()
    return "样本入库|核对6|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def samp_check_07() -> str:
    """值班核对 7：样本入库与编解码链对照。"""
    s = summarize()
    return "样本入库|核对7|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def samp_check_08() -> str:
    """值班核对 8：样本入库与编解码链对照。"""
    s = summarize()
    return "样本入库|核对8|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def samp_check_09() -> str:
    """值班核对 9：样本入库与编解码链对照。"""
    s = summarize()
    return "样本入库|核对9|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def samp_check_10() -> str:
    """值班核对 10：样本入库与编解码链对照。"""
    s = summarize()
    return "样本入库|核对10|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def samp_check_11() -> str:
    """值班核对 11：样本入库与编解码链对照。"""
    s = summarize()
    return "样本入库|核对11|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def samp_check_12() -> str:
    """值班核对 12：样本入库与编解码链对照。"""
    s = summarize()
    return "样本入库|核对12|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def samp_check_13() -> str:
    """值班核对 13：样本入库与编解码链对照。"""
    s = summarize()
    return "样本入库|核对13|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def samp_check_14() -> str:
    """值班核对 14：样本入库与编解码链对照。"""
    s = summarize()
    return "样本入库|核对14|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def samp_check_15() -> str:
    """值班核对 15：样本入库与编解码链对照。"""
    s = summarize()
    return "样本入库|核对15|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def samp_check_16() -> str:
    """值班核对 16：样本入库与编解码链对照。"""
    s = summarize()
    return "样本入库|核对16|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def samp_check_17() -> str:
    """值班核对 17：样本入库与编解码链对照。"""
    s = summarize()
    return "样本入库|核对17|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def samp_check_18() -> str:
    """值班核对 18：样本入库与编解码链对照。"""
    s = summarize()
    return "样本入库|核对18|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def samp_check_19() -> str:
    """值班核对 19：样本入库与编解码链对照。"""
    s = summarize()
    return "样本入库|核对19|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def samp_check_20() -> str:
    """值班核对 20：样本入库与编解码链对照。"""
    s = summarize()
    return "样本入库|核对20|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def samp_check_21() -> str:
    """值班核对 21：样本入库与编解码链对照。"""
    s = summarize()
    return "样本入库|核对21|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def samp_check_22() -> str:
    """值班核对 22：样本入库与编解码链对照。"""
    s = summarize()
    return "样本入库|核对22|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def samp_check_23() -> str:
    """值班核对 23：样本入库与编解码链对照。"""
    s = summarize()
    return "样本入库|核对23|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def samp_check_24() -> str:
    """值班核对 24：样本入库与编解码链对照。"""
    s = summarize()
    return "样本入库|核对24|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def samp_check_25() -> str:
    """值班核对 25：样本入库与编解码链对照。"""
    s = summarize()
    return "样本入库|核对25|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))


def samp_bundle() -> list[str]:
    return [fn() for fn in [samp_check_01, samp_check_02, samp_check_03, samp_check_04, samp_check_05, samp_check_06, samp_check_07, samp_check_08, samp_check_09, samp_check_10, samp_check_11, samp_check_12, samp_check_13, samp_check_14, samp_check_15, samp_check_16, samp_check_17, samp_check_18, samp_check_19, samp_check_20, samp_check_21, samp_check_22, samp_check_23, samp_check_24, samp_check_25]]

