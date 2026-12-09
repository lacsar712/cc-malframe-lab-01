# -*- coding: utf-8 -*-
"""畸形字节流对抗编解码台 · 样本入库。"""
from __future__ import annotations
import sqlite3
from typing import Any
from db import audit, begin_immediate, connect, metric_bump, now_iso, rollback_safe
from services.gate_policy import GateError, reconcile, sample_gate
from services.policy import validate_status


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM sample_inbound ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        # 入库列表徽标：坏头拒因/可推进现行，同一键只亮一套。
        item["gate"] = sample_gate(item)
        out.append(item)
    return out


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM sample_inbound WHERE id=?", (item_id,)).fetchone()
    if not r:
        return None
    item = dict(r)
    item["gate"] = sample_gate(item)
    return item


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("status", "草稿")
    data.setdefault("note", "")
    for key in ['sample_tag', 'blob_kind', 'size_bytes', 'fixture_path']:
        if data.get(key) in (None, ""):
            raise ValueError(f"{key}不能为空")
    try:
        data["size_bytes"] = float(data["size_bytes"])
    except (TypeError, ValueError):
        raise ValueError("size_bytes必须为数字")
    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()
    data["actor"] = actor or "system"
    cols = ['sample_tag', 'blob_kind', 'size_bytes', 'fixture_path', 'status', 'note', 'actor', 'created_at', 'updated_at']
    values = [data.get(c) for c in cols]
    ph = ", ".join("?" for _ in cols)
    conn = connect()
    try:
        begin_immediate(conn)
        try:
            cur = conn.execute(
                "INSERT INTO sample_inbound (" + ", ".join(cols) + ") VALUES (" + ph + ")",
                values,
            )
        except sqlite3.IntegrityError as exc:
            rollback_safe(conn)
            metric_bump("sample_tag_conflict")
            raise GateError("样本标号已存在，主键不撞拒绝重号：" + str(exc), http_status=409)
        item_id = int(cur.lastrowid)
        conn.commit()
    except Exception:
        rollback_safe(conn)
        raise
    finally:
        conn.close()
    audit("sample_inbound", item_id, "create", "样本入库写入", actor)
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
    conn = connect()
    try:
        begin_immediate(conn)
        conn.execute(
            "UPDATE sample_inbound SET status=?, updated_at=? WHERE id=?",
            (status, now_iso(), item_id),
        )
        conn.commit()
    except Exception:
        rollback_safe(conn)
        raise
    finally:
        conn.close()
    audit("sample_inbound", item_id, "status", str(old.get("status")) + " -> " + status, actor)
    metric_bump("sample_status_change")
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
    return {"title": "样本入库", "total": len(rows), "by_status": by}


def gate_view() -> dict[str, Any]:
    """入库列表面灯语：坏头拒因/可推进，同键只亮一套。"""
    recon = reconcile()
    return {
        "title": "样本入库 · 坏头门闩",
        "counts": recon["counts"],
        "lamps": recon["lamps"],
        "mismatches": recon["mismatches"],
        "consistent": recon["consistent"],
    }


def page_bundle() -> dict[str, Any]:
    return {
        "service": "samples_svc",
        "title": "样本入库",
        "table": "sample_inbound",
        "summary": summarize(),
        "gate": gate_view(),
        "fixture_previews": _fixture_previews(),
        "note": "坏头键呈拒因且不可推进；下游联读走 mal_gate。",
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
    """值班核对 1：主档计数与门闩灯语对照。"""
    s = summarize()
    r = reconcile()
    return "样本入库|核对1|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status")) + "|consistent=" + str(r["consistent"])

def samp_check_02() -> str:
    """值班核对 2：坏头拒因计数核对。"""
    r = reconcile()
    return "样本入库|核对2|reject=" + str(r["counts"]["samples_reject"]) + "|advance=" + str(r["counts"]["samples_advance"])

def samp_check_03() -> str:
    """值班核对 3：账实边键核对。"""
    r = reconcile()
    return "样本入库|核对3|mismatch=" + str(len(r["mismatches"])) + "|shadow=" + str(r["counts"]["frames_shadow"])

def samp_check_04() -> str:
    """值班核对 4：假绿拦截核对。"""
    r = reconcile()
    return "样本入库|核对4|ghost_jobs=" + str(r["counts"]["inflate_ghost"])

def samp_check_05() -> str:
    """值班核对 5：对账齐套核对。"""
    r = reconcile()
    return "样本入库|核对5|consistent=" + str(r["consistent"]) + "|counts=" + str(r["counts"])


def samp_bundle() -> list[str]:
    return [fn() for fn in [samp_check_01, samp_check_02, samp_check_03, samp_check_04, samp_check_05]]
