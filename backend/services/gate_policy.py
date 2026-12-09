# -*- coding: utf-8 -*-
"""坏头门闩 · 现行口径唯一判定源。

入库列表（samples）、帧详情（frames）、解压进度策略（inflate）三面共用本模块的
判定结果，禁止各面自行解释坏头/正帧。同一键只亮一套灯：
  - LAMP_REJECT  坏头拒因：红，带 reason，不可推进；
  - LAMP_ADVANCE 可推进：绿，仅在试档实测通过 MF01 帧解析且主档非坏态时点亮。
坏头徽与正帧徽互斥，禁并写。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from db import connect
from services.codec_core import MAGIC_MF, parse_frame, sniff_magic

# 主档上凡属畸形态的样本，一律按坏头拒。
BAD_MASTER_STATUSES = ("坏魔数", "截断", "越界", "失败")
FORMAL_STATUS = "正式"
MAGIC_MF_HEX = MAGIC_MF.hex()

LAMP_REJECT = "reject"
LAMP_ADVANCE = "advance"


class GateError(ValueError):
    """门闩驳回：携带拒因与三面同拒所需的 face 快照。"""

    def __init__(self, reason: str, *, http_status: int = 400, face: dict[str, Any] | None = None):
        super().__init__(reason)
        self.reason = reason
        self.http_status = http_status
        self.face = face or {}


def _read_blob(fixture_path: Any) -> tuple[bytes | None, str | None]:
    if not fixture_path:
        return None, "试档路径为空"
    try:
        fp = Path(str(fixture_path))
        if not fp.is_file():
            return None, "试档不存在：" + str(fp)
        return fp.read_bytes(), None
    except OSError as exc:  # 试档不可读本身就是拒因，绝不放行
        return None, "试档读取失败：" + str(exc)


def sample_gate(sample: dict[str, Any]) -> dict[str, Any]:
    """对单个样本主档执行现行口径判定。

    重新读取试档字节做嗅探+帧解析（不信任任何手填字段），并结合主档状态。
    返回结构即三面灯语的唯一数据来源。
    """
    tag = str(sample.get("sample_tag") or "")
    master = str(sample.get("status") or "未知")
    blob, read_err = _read_blob(sample.get("fixture_path"))

    reasons: list[str] = []
    magic = ""
    payload_len: int | None = None
    if read_err:
        sniff = {"status": "失败"}
        parsed = {"status": "失败"}
        reasons.append(read_err)
    else:
        sniff = sniff_magic(blob or b"")
        parsed = parse_frame(blob or b"")
        magic = str(sniff.get("magic") or "")
        if sniff.get("status") != "成功":
            reasons.append("嗅探拒因：" + str(sniff.get("reason") or "未知魔数"))
        if parsed.get("status") != "成功":
            reasons.append("帧解析拒因：" + str(parsed.get("reason") or "非MF01帧"))
        else:
            payload_len = parsed.get("payload_len")
    if master in BAD_MASTER_STATUSES:
        reasons.append("样本主档态为「" + master + "」未清")

    lamp = LAMP_REJECT if reasons else LAMP_ADVANCE
    return {
        "sample_tag": tag,
        "lamp": lamp,
        "lamp_zh": "坏头拒因" if lamp == LAMP_REJECT else "可推进",
        "advanceable": lamp == LAMP_ADVANCE,
        "reason": "；".join(reasons),
        "magic": magic or ((blob or b"")[:4].hex()),
        "master_status": master,
        "payload_len": payload_len,
    }


def get_sample(conn, sample_tag: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM sample_inbound WHERE sample_tag=?", (sample_tag,)
    ).fetchone()
    return dict(row) if row else None


def get_frame_by_sample(conn, sample_tag: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM frame_parse WHERE sample_tag=?", (sample_tag,)
    ).fetchone()
    return dict(row) if row else None


def assert_frame_admission(conn, sample_tag: str, magic_hex: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """帧解析写口门闩：坏头键在此被拒，绝不产出正式帧主行/边键。

    须在 BEGIN IMMEDIATE 事务内调用（调用方负责抢锁）。
    """
    sample = get_sample(conn, sample_tag)
    if not sample:
        raise GateError("样本主档不存在，缺边键拒绝入帧：" + str(sample_tag))
    gate = sample_gate(sample)
    if gate["lamp"] == LAMP_REJECT:
        raise GateError(
            "坏魔数字节流拒绝写入正式帧解析：" + gate["reason"],
            face=gate,
        )
    # 手填魔数必须与台内标准帧头 MF01 一致，防伪造魔数绕过。
    if magic_hex not in (None, "") and str(magic_hex).strip().lower() != MAGIC_MF_HEX:
        raise GateError("魔数与台内标准帧头MF01不符，拒绝入帧：" + str(magic_hex), face=gate)
    existing = get_frame_by_sample(conn, sample_tag)
    if existing:
        raise GateError(
            "样本「%s」已挂靠正式帧 %s，串行驳回重复入帧" % (sample_tag, existing.get("frame_no")),
            http_status=409,
            face=gate,
        )
    return sample, gate


def assert_inflate_admission(conn, frame_no: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """解压进度策略写口门闩：只认正式帧主行，源头坏头/幽灵帧一律拒，杜绝假绿。"""
    row = conn.execute("SELECT * FROM frame_parse WHERE frame_no=?", (frame_no,)).fetchone()
    if not row:
        raise GateError("帧主行不存在，拒绝挂靠幽灵帧：" + str(frame_no))
    frame = dict(row)
    if frame.get("status") != FORMAL_STATUS:
        raise GateError(
            "帧「%s」未升正（当前「%s」），压缩层拒绝推进" % (frame_no, frame.get("status")),
        )
    sample = get_sample(conn, str(frame.get("sample_tag") or ""))
    if not sample:
        raise GateError("帧边键悬挂：样本主档缺失，压缩层拒绝解压：" + str(frame.get("sample_tag")))
    gate = sample_gate(sample)
    if gate["lamp"] == LAMP_REJECT:
        raise GateError(
            "源头坏头未清，压缩层拒绝渲染假绿：" + gate["reason"],
            face=gate,
        )
    return frame, sample, gate


def assert_archive_admission(conn, job_no: str) -> dict[str, Any]:
    """归档写口门闩：解压单必须存在且挂在可推进正式帧上，阻断幽灵向下游蔓延。"""
    job = conn.execute("SELECT * FROM inflate_job WHERE job_no=?", (job_no,)).fetchone()
    if not job:
        raise GateError("解压单不存在，拒绝挂靠幽灵作业：" + str(job_no))
    frame, _sample, gate = assert_inflate_admission(conn, str(dict(job).get("frame_no") or ""))
    return frame


def _job_lamp(frame_by_no: dict[str, dict[str, Any]], shadow_frame_nos: set[str],
              gate_by_tag: dict[str, dict[str, Any]], job: dict[str, Any]) -> dict[str, Any]:
    frame = frame_by_no.get(str(job.get("frame_no") or ""))
    reasons: list[str] = []
    if not frame:
        reasons.append("幽灵帧：帧主行不存在")
    else:
        if frame.get("frame_no") in shadow_frame_nos:
            tag = str(frame.get("sample_tag") or "")
            g = gate_by_tag.get(tag)
            reasons.append("影子入帧：" + (g["reason"] if g else "帧边键异常"))
        if frame.get("status") != FORMAL_STATUS:
            reasons.append("帧未升正")
    lamp = LAMP_REJECT if reasons else LAMP_ADVANCE
    return {
        "job_no": job.get("job_no"),
        "frame_no": job.get("frame_no"),
        "lamp": lamp,
        "lamp_zh": "坏头拒因" if lamp == LAMP_REJECT else "可推进",
        "advanceable": lamp == LAMP_ADVANCE,
        "reason": "；".join(reasons),
    }


def reconcile() -> dict[str, Any]:
    """三面对账：样本主档计数 ↔ 帧挂靠边键 ↔ 解压策略，影子不得当正式。"""
    with connect() as conn:
        samples = [dict(r) for r in conn.execute("SELECT * FROM sample_inbound").fetchall()]
        frames = [dict(r) for r in conn.execute("SELECT * FROM frame_parse").fetchall()]
        jobs = [dict(r) for r in conn.execute("SELECT * FROM inflate_job").fetchall()]

    gate_by_tag = {s["sample_tag"]: sample_gate(s) for s in samples}
    frame_by_no = {f["frame_no"]: f for f in frames}

    shadow_frames: list[dict[str, Any]] = []
    formal_frame_nos: set[str] = set()
    for f in frames:
        tag = str(f.get("sample_tag") or "")
        gate = gate_by_tag.get(tag)
        reasons = []
        if gate is None:
            reasons.append("帧边键悬挂：样本主档缺失")
        elif gate["lamp"] == LAMP_REJECT:
            reasons.append("坏头键却写入帧行：" + gate["reason"])
        if f.get("status") != FORMAL_STATUS:
            reasons.append("帧未升正（非正帧徽）")
        if reasons:
            shadow_frames.append({
                "frame_no": f.get("frame_no"),
                "sample_tag": tag,
                "lamp": LAMP_REJECT,
                "lamp_zh": "坏头拒因",
                "reason": "；".join(reasons),
            })
        elif f.get("status") == FORMAL_STATUS:
            formal_frame_nos.add(str(f.get("frame_no")))
    shadow_frame_nos = {str(s["frame_no"]) for s in shadow_frames}

    ghost_jobs: list[dict[str, Any]] = []
    job_lamps: list[dict[str, Any]] = []
    for j in jobs:
        lamp = _job_lamp(frame_by_no, shadow_frame_nos, gate_by_tag, j)
        job_lamps.append(lamp)
        if lamp["lamp"] == LAMP_REJECT:
            ghost_jobs.append(lamp)

    reject_lamps = [g for g in gate_by_tag.values() if g["lamp"] == LAMP_REJECT]
    advance_lamps = [g for g in gate_by_tag.values() if g["lamp"] == LAMP_ADVANCE]
    advance_tags = {g["sample_tag"] for g in advance_lamps}

    # 账实：正式帧边键必须 1:1 挂靠可推进样本，且每键至多一行。
    mismatches: list[str] = []
    formal_frames = [f for f in frames if f.get("status") == FORMAL_STATUS]
    if len(formal_frames) != len({f["sample_tag"] for f in formal_frames}):
        mismatches.append("正式帧边键出现一键多行，计数撕裂")
    for f in formal_frames:
        if f["sample_tag"] not in advance_tags:
            mismatches.append("正式帧 %s 挂靠在坏头/缺失键 %s 上" % (f.get("frame_no"), f.get("sample_tag")))
    for j in jobs:
        if str(j.get("frame_no")) not in formal_frame_nos and not any(
            gj["job_no"] == j.get("job_no") for gj in ghost_jobs
        ):
            mismatches.append("解压单 %s 未挂靠正式帧" % j.get("job_no"))

    return {
        "lamps": sorted(gate_by_tag.values(), key=lambda g: g["sample_tag"]),
        "job_lamps": job_lamps,
        "shadow_frames": shadow_frames,
        "ghost_jobs": ghost_jobs,
        "counts": {
            "samples_total": len(samples),
            "samples_reject": len(reject_lamps),
            "samples_advance": len(advance_lamps),
            "frames_total": len(frames),
            "frames_formal": len(formal_frame_nos),
            "frames_shadow": len(shadow_frames),
            "inflate_total": len(jobs),
            "inflate_ghost": len(ghost_jobs),
        },
        "mismatches": mismatches,
        "consistent": not mismatches and not shadow_frames and not ghost_jobs,
    }
