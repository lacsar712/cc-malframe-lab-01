# -*- coding: utf-8 -*-
"""畸形字节流对抗编解码台 · 压缩层解压。"""
from __future__ import annotations
import sqlite3
from typing import Any
from db import audit, begin_immediate, connect, metric_bump, now_iso, rollback_safe
from services.gate_policy import GateError, assert_inflate_admission, reconcile
from services.policy import validate_status


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM inflate_job ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    recon = reconcile()
    lamp_by_job = {str(j["job_no"]): j for j in recon["job_lamps"]}
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        # 解压进度策略灯：只认真正可推进的正式帧，幽灵/影子一律红，绝不假绿。
        item["gate"] = lamp_by_job.get(str(item.get("job_no")))
        out.append(item)
    return out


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
    try:
        data["ratio"] = float(data["ratio"])
    except (TypeError, ValueError):
        raise ValueError("ratio必须为数字")
    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()
    data["actor"] = actor or "system"
    cols = ['job_no', 'frame_no', 'algo', 'ratio', 'status', 'note', 'actor', 'created_at', 'updated_at']
    conn = connect()
    try:
        begin_immediate(conn)
        frame, sample, gate = assert_inflate_admission(conn, str(data["frame_no"]))
        # 门闩放行才允许写解压单；状态沿用现有策略口径，不渲染齐套假绿。
        values = [data.get(c) for c in cols]
        ph = ", ".join("?" for _ in cols)
        try:
            cur = conn.execute(
                "INSERT INTO inflate_job (" + ", ".join(cols) + ") VALUES (" + ph + ")",
                values,
            )
        except sqlite3.IntegrityError as exc:
            rollback_safe(conn)
            metric_bump("inflate_race_conflict")
            raise GateError("并发写被唯一约束串行驳回：" + str(exc), http_status=409, face=gate)
        item_id = int(cur.lastrowid)
        conn.commit()
    except GateError:
        rollback_safe(conn)
        metric_bump("inflate_gate_reject")
        raise
    except Exception:
        rollback_safe(conn)
        raise
    finally:
        conn.close()
    metric_bump("inflate_admitted")
    audit("inflate_job", item_id, "create",
          "门闩放行压缩层写入：frame=" + str(data["frame_no"]) + " sample=" + str(sample.get("sample_tag")), actor)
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
    conn = connect()
    try:
        begin_immediate(conn)
        # 改态也过同一道门闩：坏头/幽灵帧不得借改态点亮可解压绿。
        assert_inflate_admission(conn, str(old.get("frame_no") or ""))
        conn.execute(
            "UPDATE inflate_job SET status=?, updated_at=? WHERE id=?",
            (status, now_iso(), item_id),
        )
        conn.commit()
    except GateError:
        rollback_safe(conn)
        metric_bump("inflate_gate_reject")
        raise
    except Exception:
        rollback_safe(conn)
        raise
    finally:
        conn.close()
    audit("inflate_job", item_id, "status", str(old.get("status")) + " -> " + status, actor)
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
    return {"title": "压缩层解压", "total": len(rows), "by_status": by}


def gate_view() -> dict[str, Any]:
    """解压进度策略面灯语：与入库列表、帧详情同源，假绿必红。"""
    recon = reconcile()
    return {
        "title": "压缩层解压 · 坏头门闩",
        "counts": recon["counts"],
        "job_lamps": recon["job_lamps"],
        "ghost_jobs": recon["ghost_jobs"],
        "shadow_frames": recon["shadow_frames"],
        "mismatches": recon["mismatches"],
        "consistent": recon["consistent"],
    }


def page_bundle() -> dict[str, Any]:
    return {
        "service": "inflate_svc",
        "title": "压缩层解压",
        "table": "inflate_job",
        "summary": summarize(),
        "gate": gate_view(),
        "note": "只挂靠正式帧；坏头/幽灵帧在本面呈拒因，不渲染可解压假绿。",
        "key_field": "job_no",
    }

def infl_check_01() -> str:
    """值班核对 1：解压策略与门闩灯语对照。"""
    s = summarize()
    r = reconcile()
    return "压缩层解压|核对1|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status")) + "|consistent=" + str(r["consistent"])

def infl_check_02() -> str:
    """值班核对 2：幽灵帧假绿核对。"""
    r = reconcile()
    return "压缩层解压|核对2|ghost=" + str(r["counts"]["inflate_ghost"]) + "|total=" + str(r["counts"]["inflate_total"])

def infl_check_03() -> str:
    """值班核对 3：影子入帧核对。"""
    r = reconcile()
    return "压缩层解压|核对3|shadow_frames=" + str(r["counts"]["frames_shadow"])

def infl_check_04() -> str:
    """值班核对 4：账实一致性核对。"""
    r = reconcile()
    return "压缩层解压|核对4|consistent=" + str(r["consistent"]) + "|mismatch=" + str(len(r["mismatches"]))

def infl_check_05() -> str:
    """值班核对 5：正帧挂靠核对。"""
    r = reconcile()
    return "压缩层解压|核对5|formal_frames=" + str(r["counts"]["frames_formal"]) + "|advance_samples=" + str(r["counts"]["samples_advance"])


def infl_bundle() -> list[str]:
    return [fn() for fn in [infl_check_01, infl_check_02, infl_check_03, infl_check_04, infl_check_05]]
