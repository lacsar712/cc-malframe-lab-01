# -*- coding: utf-8 -*-
"""联读门闩 · 畸形字节流对抗编解码台。"""
from __future__ import annotations
from typing import Any
from db import connect
from services.codec_core import probe_chain
from services.inflate_svc import reconcile_jobs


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
    return {
        "ref": ref,
        "pages": out,
        "rules": rules_bundle(),
        "readiness": {
            "summary_zh": "编解码链齐套概览",
            "checks": checks,
        },
    }


def triage() -> dict[str, Any]:
    items = []
    snap = snapshot()
    for c in snap["readiness"]["checks"]:
        if not c["ok"]:
            items.append({"kind": "缺册", "ref": c["title"], "text": c["detail"]})
    for slug, _, table, title, *_ in [('samples', 'samples_svc', 'sample_inbound', '样本入库', 'sample_tag', 'blob_kind', 'size_bytes', ['sample_tag', 'blob_kind', 'size_bytes', 'fixture_path']), ('frames', 'frames_svc', 'frame_parse', '魔数与帧解析', 'frame_no', 'sample_tag', 'magic_hex', ['frame_no', 'sample_tag', 'magic_hex', 'payload_len']), ('inflate', 'inflate_svc', 'inflate_job', '压缩层解压', 'job_no', 'frame_no', 'algo', ['job_no', 'frame_no', 'algo', 'ratio']), ('archives', 'archives_svc', 'archive_expand', '归档展开', 'arc_no', 'job_no', 'inner_count', ['arc_no', 'job_no', 'inner_count', 'depth']), ('checksums', 'checksums_svc', 'checksum_verify', '校验和核验', 'chk_no', 'arc_no', 'algo', ['chk_no', 'arc_no', 'expect_hex', 'got_hex']), ('reports', 'reports_svc', 'fight_report', '对抗报告', 'rpt_no', 'chk_no', 'score', ['rpt_no', 'chk_no', 'score', 'verdict']), ('releases', 'releases_svc', 'release_sign', '放行签发', 'rel_no', 'rpt_no', 'signer', ['rel_no', 'rpt_no', 'signer', 'seal'])]:
        with connect() as conn:
            bad = conn.execute(
                f"SELECT count(*) AS c FROM {table} WHERE status IN ('失败','坏魔数','截断','越界')"
            ).fetchone()["c"]
        if bad:
            items.append({"kind": "对抗未闭", "ref": title, "text": f"有{bad}条失败或畸形态"})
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
    }


def run_probe(hex_payload: str, expect: str = "") -> dict[str, Any]:
    data = bytes.fromhex(hex_payload.replace(" ", "")) if hex_payload else b""
    return probe_chain(data, expect or None)


def _row(r) -> dict[str, Any]:
    return dict(r)


def faces(ref: str = "") -> dict[str, Any]:
    """三面对账：样本主档计数 ↔ 帧挂靠边 ↔ 解压现行灯。

    同一键只亮一套现行灯：坏头拒因（不可推进）或升正现行（可推进），禁止并写。
    """
    from services.stream_gate import BAD_STATUS, FORMAL_STATUS

    with connect() as conn:
        samples = [_row(r) for r in conn.execute("SELECT * FROM sample_inbound ORDER BY id DESC").fetchall()]
        frames = [_row(r) for r in conn.execute("SELECT * FROM frame_parse ORDER BY id DESC").fetchall()]
        jobs = [_row(r) for r in conn.execute("SELECT * FROM inflate_job ORDER BY id DESC").fetchall()]

    if ref:
        samples = [s for s in samples if str(s.get("sample_tag")) == ref]
        frames = [f for f in frames if str(f.get("sample_tag")) == ref]

    sample_state = {str(s["sample_tag"]): s for s in samples}
    formal_samples = [s for s in samples if str(s.get("status")) == FORMAL_STATUS]
    formal_frames = [f for f in frames if str(f.get("status")) == FORMAL_STATUS]
    bad_samples = [s for s in samples if str(s.get("status")) in BAD_STATUS]

    # 逐键现行灯：只允许一套。
    keys: list[dict[str, Any]] = []
    for tag, s in sample_state.items():
        sstat = str(s.get("status") or "")
        f = next((x for x in formal_frames if str(x.get("sample_tag")) == tag), None)
        if sstat in BAD_STATUS:
            keys.append({
                "key": tag, "light": "reject", "advanceable": False,
                "badge": "坏头拒因", "reason": str(s.get("note") or ""),
                "formal_count": 0,
            })
        elif f is not None:
            keys.append({
                "key": tag, "light": "current", "advanceable": True,
                "badge": "正帧现行", "reason": "", "formal_count": 1,
            })
        else:
            keys.append({
                "key": tag, "light": "pending", "advanceable": False,
                "badge": "待升正", "reason": "", "formal_count": 0,
            })

    # 解压面：影子入帧不得计入可解压。与 inflate_svc 共用同一对账口径。
    if ref:
        frame_nos = {str(f.get("frame_no")) for f in frames}
        job_rows = [j for j in jobs if str(j.get("frame_no")) in frame_nos]
    else:
        job_rows = jobs
    recon = reconcile_jobs(job_rows)
    shadow_jobs = recon["shadow_blocked"]["jobs"]
    ok_jobs = recon["decompressible"]["jobs"]

    mismatches: list[dict[str, Any]] = []
    for f in formal_frames:
        tag = str(f.get("sample_tag"))
        if tag not in sample_state:
            mismatches.append({"kind": "帧挂靠边无样本", "key": tag, "detail": str(f.get("frame_no"))})
        elif str(sample_state[tag].get("status")) in BAD_STATUS:
            mismatches.append({"kind": "坏头挂正帧", "key": tag, "detail": str(f.get("frame_no"))})
        elif str(sample_state[tag].get("status")) != FORMAL_STATUS:
            mismatches.append({"kind": "正帧无正样", "key": tag, "detail": str(f.get("frame_no"))})
    for s in formal_samples:
        if not any(str(f.get("sample_tag")) == str(s["sample_tag"]) for f in formal_frames):
            mismatches.append({"kind": "正样无正帧", "key": str(s["sample_tag"]), "detail": "帧挂靠边缺失"})
    for tag in [str(s["sample_tag"]) for s in bad_samples]:
        if any(str(f.get("sample_tag")) == tag for f in formal_frames):
            mismatches.append({"kind": "坏头徽与正帧徽并写", "key": tag, "detail": "同键双灯"})

    # 影子入帧：已隔离，不计入可解压，单列撕裂边供页面核对。
    torn_edges = [
        {"key": str(j.get("job_no")), "frame_no": str(j.get("frame_no")), "detail": str(j.get("shadow_reason") or "影子入帧·不可解压")}
        for j in shadow_jobs
    ]

    return {
        "ref": ref,
        "cutover": {
            "mode": "现行口径·坏头拒因/正帧现行二选一",
            "settled": True,
            "flag": "切流·单口径",
            "note": "敲定后不改口：坏头不可推进，升正后两侧只亮可推进现行",
        },
        "bad_head": {"count": len(bad_samples), "samples": [str(s["sample_tag"]) for s in bad_samples]},
        "formal": {"sample_count": len(formal_samples), "frame_count": len(formal_frames)},
        "inflate": {"decompressible": len(ok_jobs), "shadow_blocked": len(shadow_jobs)},
        "keys": keys,
        "mismatches": mismatches,
        "torn_edges": torn_edges,
        "reconciled": len(mismatches) == 0,
    }

