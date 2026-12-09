# -*- coding: utf-8 -*-
"""畸形字节流对抗编解码台 · 魔数与帧解析。"""
from __future__ import annotations
import sqlite3
from typing import Any
from db import audit, begin_immediate, connect, metric_bump, now_iso, rollback_safe
from services.gate_policy import FORMAL_STATUS, GateError, assert_frame_admission, reconcile
from services.policy import validate_status


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM frame_parse ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM frame_parse WHERE id=?", (item_id,)).fetchone()
    return dict(r) if r else None


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("note", "")
    for key in ['frame_no', 'sample_tag', 'magic_hex', 'payload_len']:
        if data.get(key) in (None, ""):
            raise ValueError(f"{key}不能为空")
    # 魔数是十六进制标识，保留文本；拒绝任何数字型伪造/抹写。
    data["magic_hex"] = str(data["magic_hex"]).strip().lower()
    if data["magic_hex"] != "4d463031":
        raise GateError("魔数与台内标准帧头MF01不符，拒绝入帧：" + data["magic_hex"])
    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()
    data["actor"] = actor or "system"
    cols = ['frame_no', 'sample_tag', 'magic_hex', 'payload_len', 'status', 'note', 'actor', 'created_at', 'updated_at']
    conn = connect()
    try:
        # 抢库级写锁：两路并发入帧在此排队，门闩+唯一索引共同保证只落一行。
        begin_immediate(conn)
        sample, gate = assert_frame_admission(conn, data["sample_tag"], data["magic_hex"])
        try:
            payload_len = int(float(data["payload_len"]))
        except (TypeError, ValueError):
            raise ValueError("payload_len必须为整数")
        # 实测帧头负载长度为准，防止声明长度与试档撕裂。
        if gate.get("payload_len") is not None and payload_len != int(gate["payload_len"]):
            raise GateError(
                "声明负载长度%s与试档实测%s不符，拒绝入帧" % (payload_len, gate["payload_len"]),
                face=gate,
            )
        # 门闩放行后唯一现行口径：写入即正帧，坏头徽与正帧徽禁并写。
        data["status"] = FORMAL_STATUS
        values = [data.get(c) for c in cols]
        ph = ", ".join("?" for _ in cols)
        try:
            cur = conn.execute(
                "INSERT INTO frame_parse (" + ", ".join(cols) + ") VALUES (" + ph + ")",
                values,
            )
        except sqlite3.IntegrityError as exc:
            rollback_safe(conn)
            metric_bump("frame_race_conflict")
            raise GateError("并发抢入帧被唯一约束串行驳回：" + str(exc), http_status=409, face=gate)
        item_id = int(cur.lastrowid)
        conn.commit()
    except Exception:
        rollback_safe(conn)
        raise
    finally:
        conn.close()
    metric_bump("frame_admitted")
    metric_bump("frame_total")
    audit("frame_parse", item_id, "create", "门闩放行正式帧写入：" + data["sample_tag"], actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    validate_status("frame_parse", status)
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    # 坏头键上的帧禁止被人工改回可推进态。
    if status == FORMAL_STATUS:
        with connect() as check:
            from services.gate_policy import get_sample, sample_gate
            sample = get_sample(check, str(old.get("sample_tag") or ""))
            if sample:
                gate = sample_gate(sample)
                if gate["lamp"] != "advance":
                    raise GateError("坏头键禁止升正：" + gate["reason"], face=gate)
    conn = connect()
    try:
        begin_immediate(conn)
        conn.execute(
            "UPDATE frame_parse SET status=?, updated_at=? WHERE id=?",
            (status, now_iso(), item_id),
        )
        conn.commit()
    except Exception:
        rollback_safe(conn)
        raise
    finally:
        conn.close()
    audit("frame_parse", item_id, "status", str(old.get("status")) + " -> " + status, actor)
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
    return {"title": "魔数与帧解析", "total": len(rows), "by_status": by}


def gate_view() -> dict[str, Any]:
    """帧详情面灯语：与入库列表、解压策略同源。"""
    recon = reconcile()
    return {
        "title": "魔数与帧解析 · 坏头门闩",
        "counts": recon["counts"],
        "shadow_frames": recon["shadow_frames"],
        "lamps": recon["lamps"],
        "mismatches": recon["mismatches"],
        "consistent": recon["consistent"],
    }


def page_bundle() -> dict[str, Any]:
    return {
        "service": "frames_svc",
        "title": "魔数与帧解析",
        "table": "frame_parse",
        "summary": summarize(),
        "gate": gate_view(),
        "note": "坏魔数字节流不得写入正式帧；写口走 gate_policy 串行门闩，下游联读走 mal_gate。",
        "key_field": "frame_no",
    }

def fram_check_01() -> str:
    """值班核对 1：帧挂靠边键与样本主档账实对照。"""
    s = summarize()
    r = reconcile()
    return "魔数与帧解析|核对1|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status")) + "|consistent=" + str(r["consistent"])

def fram_check_02() -> str:
    """值班核对 2：影子帧核对。"""
    r = reconcile()
    return "魔数与帧解析|核对2|shadow=" + str(r["counts"]["frames_shadow"]) + "|formal=" + str(r["counts"]["frames_formal"])

def fram_check_03() -> str:
    """值班核对 3：边键撕裂核对。"""
    r = reconcile()
    return "魔数与帧解析|核对3|mismatch=" + str(len(r["mismatches"])) + "|consistent=" + str(r["consistent"])

def fram_check_04() -> str:
    """值班核对 4：门闩三面灯语核对。"""
    r = reconcile()
    return "魔数与帧解析|核对4|reject=" + str(r["counts"]["samples_reject"]) + "|advance=" + str(r["counts"]["samples_advance"])

def fram_check_05() -> str:
    """值班核对 5：正帧计数核对。"""
    r = reconcile()
    return "魔数与帧解析|核对5|frames_total=" + str(r["counts"]["frames_total"]) + "|formal=" + str(r["counts"]["frames_formal"])

def fram_check_06() -> str:
    """值班核对 6：幽灵解压核对。"""
    r = reconcile()
    return "魔数与帧解析|核对6|ghost_jobs=" + str(r["counts"]["inflate_ghost"])

def fram_check_07() -> str:
    """值班核对 7：账实一致性核对。"""
    r = reconcile()
    return "魔数与帧解析|核对7|consistent=" + str(r["consistent"]) + "|mismatch=" + str(len(r["mismatches"]))

def fram_check_08() -> str:
    """值班核对 8：拒因留痕核对。"""
    r = reconcile()
    return "魔数与帧解析|核对8|shadow=" + str(len(r["shadow_frames"])) + "|ghost=" + str(len(r["ghost_jobs"]))


def fram_bundle() -> list[str]:
    return [fn() for fn in [fram_check_01, fram_check_02, fram_check_03, fram_check_04, fram_check_05, fram_check_06, fram_check_07, fram_check_08]]
