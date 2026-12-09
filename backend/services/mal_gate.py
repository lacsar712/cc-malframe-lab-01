# -*- coding: utf-8 -*-
"""联读门闩 · 畸形字节流对抗编解码台。"""
from __future__ import annotations
from typing import Any
from db import connect, metric_get_all
from services import cutover_svc
from services.gate_policy import LAMP_ADVANCE, LAMP_REJECT, reconcile, sample_gate
from services.codec_core import probe_chain


def snapshot(ref: str = "") -> dict[str, Any]:
    with connect() as conn:
        packs = {
        "samples": conn.execute("SELECT * FROM sample_inbound ORDER BY id DESC LIMIT 8").fetchall(),
        "frames": conn.execute("SELECT * FROM frame_parse ORDER BY id DESC LIMIT 8").fetchall(),
        "inflate": conn.execute("SELECT * FROM inflate_job ORDER BY id DESC LIMIT 8").fetchall(),
        "archives": conn.execute("SELECT * FROM archive_expand ORDER BY id DESC LIMIT 8").fetchall(),
        "checksums": conn.execute("SELECT * FROM checksum_verify ORDER BY id DESC LIMIT 8").fetchall(),
        "reports": conn.execute("SELECT * FROM fight_report ORDER BY id DESC LIMIT 8").fetchall(),
        "releases": conn.execute("SELECT * FROM release_sign ORDER BY id DESC LIMIT 8").fetchall(),
        }
    out = {k: [dict(r) for r in rows] for k, rows in packs.items()}
    checks = []
    for k, rows in out.items():
        ok = bool(rows)
        checks.append({
            "title": k,
            "ok": ok,
            "detail": ("已有记录" if ok else "尚无记录") + (f" · 引用={ref}" if ref else ""),
        })
    from services.rules import rules_bundle
    recon = reconcile()
    return {
        "ref": ref,
        "pages": out,
        "rules": rules_bundle(),
        "readiness": {
            "summary_zh": "编解码链齐套概览",
            "checks": checks,
        },
        "gate": _gate_readiness(recon),
        "reconcile": recon,
        "cutover": cutover_svc.bundle(),
        "metrics": metric_get_all(),
    }


def _gate_readiness(recon: dict[str, Any]) -> dict[str, Any]:
    """三面同拒/同亮的门闩就绪块：坏头拒因与可推进现行互斥。"""
    checks = []
    for lamp in recon["lamps"]:
        checks.append({
            "title": lamp["sample_tag"],
            "ok": lamp["lamp"] == LAMP_ADVANCE,
            "lamp": lamp["lamp"],
            "lamp_zh": lamp["lamp_zh"],
            "reason": lamp.get("reason", ""),
            "advanceable": lamp["advanceable"],
        })
    return {
        "summary_zh": "坏头门闩三面口径（入库/帧详情/解压策略同源）",
        "checks": checks,
        "counts": recon["counts"],
        "consistent": recon["consistent"],
        "mismatches": recon["mismatches"],
        "reject_count": recon["counts"]["samples_reject"],
        "advance_count": recon["counts"]["samples_advance"],
    }


def triage() -> dict[str, Any]:
    items = []
    snap = snapshot()
    for c in snap["readiness"]["checks"]:
        if not c["ok"]:
            items.append({"kind": "缺册", "ref": c["title"], "text": c["detail"]})
    for slug, _, table, title, *_ in [('samples', 'samples_svc', 'sample_inbound', '样本入库', 'sample_tag', 'blob_kind', 'size_bytes', ['sample_tag', 'blob_kind', 'size_bytes', 'fixture_path']), ('frames', 'frames_svc', 'frame_parse', '魔数与帧解析', 'frame_no', 'sample_tag', 'magic_hex', ['frame_no', 'sample_tag', 'magic_hex', 'payload_len']), ('inflate', 'inflate_svc', 'inflate_job', '压缩层解压', 'job_no', 'frame_no', 'algo', ['job_no', 'frame_no', 'algo', 'ratio']), ('archives', 'archives_svc', 'archive_expand', '归档展开', 'arc_no', 'job_no', 'inner_count', ['arc_no', 'job_no', 'inner_count', 'depth']), ('checksums', 'checksums_svc', 'checksum_verify', 'checksum_verify', 'chk_no', 'arc_no', 'algo', ['chk_no', 'arc_no', 'expect_hex', 'got_hex']), ('reports', 'reports_svc', 'fight_report', '对抗报告', 'rpt_no', 'chk_no', 'score', ['rpt_no', 'chk_no', 'score', 'verdict']), ('releases', 'releases_svc', 'release_sign', '放行签发', 'rel_no', 'rpt_no', 'signer', ['rel_no', 'rpt_no', 'signer', 'seal'])]:
        with connect() as conn:
            bad = conn.execute(
                f"SELECT count(*) AS c FROM {table} WHERE status IN ('失败','坏魔数','截断','越界')"
            ).fetchone()["c"]
        if bad:
            items.append({"kind": "对抗未闭", "ref": title, "text": f"有{bad}条失败或畸形态"})
    recon = snap["reconcile"]
    for lamp in recon["lamps"]:
        if lamp["lamp"] == LAMP_REJECT:
            items.append({"kind": "坏头拒因", "ref": lamp["sample_tag"], "text": lamp["reason"]})
    for shadow in recon["shadow_frames"]:
        items.append({"kind": "影子入帧", "ref": str(shadow["frame_no"]), "text": shadow["reason"]})
    for ghost in recon["ghost_jobs"]:
        items.append({"kind": "解压假绿", "ref": str(ghost["job_no"]), "text": ghost["reason"]})
    for mm in recon["mismatches"]:
        items.append({"kind": "账实撕裂", "ref": "对账", "text": mm})
    from services.rules import all_rule_entries
    for e in all_rule_entries():
        if e.get("status") in {"草稿", "试解", "失败"}:
            items.append({"kind": "规则提示", "ref": e["slug"], "text": e["hint"]})
    return {"count": len(items), "items": items}


def board() -> dict[str, Any]:
    t = triage()
    from services.rules import rules_bundle
    return {
        "title": "畸形字节流对抗编解码台",
        "triage": t,
        "chain": "样本入库 → 魔数帧解析 → 压缩解压 → 归档展开 → 校验核验 → 对抗报告 → 放行签发",
        "rules": rules_bundle(),
        "gate": _gate_readiness(reconcile()),
    }


def run_probe(hex_payload: str, expect: str = "") -> dict[str, Any]:
    data = bytes.fromhex(hex_payload.replace(" ", "")) if hex_payload else b""
    return probe_chain(data, expect or None)


def gate_reconcile() -> dict[str, Any]:
    return reconcile()


def gate_cutover(workers: int = 8) -> dict[str, Any]:
    # 切流键固定指向好帧试档，验收连续零失败/主键不撞/重载不吞单。
    return cutover_svc.stress_round("SMP-CUT", workers=workers)


def cutover_bundle() -> dict[str, Any]:
    return cutover_svc.bundle()
