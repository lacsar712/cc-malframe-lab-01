# -*- coding: utf-8 -*-
"""切流压测 · 第二目标。

在真实写口（samples_svc/frames_svc/inflate_svc 的 BEGIN IMMEDIATE + 门闩 + 唯一索引）
上连续抢入同一键，验收三条硬指标：
  1. 连续零失败（每个并发尝试都得到确定结果：恰好一次放行，其余串行冲突，无异常逃逸）；
  2. 主键不撞（frame_parse 对同一样本只落一行，边键不撕裂）；
  3. 重载不吞单（结果落 gate_cutover 表，新连接/重启后 run 记录与帧行仍可对账）。
"""
from __future__ import annotations

import sqlite3
import threading
from typing import Any

from db import begin_immediate, connect, metric_bump, now_iso, rollback_safe
from services import frames_svc, samples_svc
from services.codec_core import MAGIC_MF
from services.gate_policy import GateError, FORMAL_STATUS


def _find_or_create_sample(tag: str, fixture_path: str, actor: str) -> dict[str, Any]:
    with connect() as conn:
        row = conn.execute("SELECT * FROM sample_inbound WHERE sample_tag=?", (tag,)).fetchone()
    if row:
        return dict(row)
    payload = {
        "sample_tag": tag,
        "blob_kind": "切流帧",
        "size_bytes": 64,
        "fixture_path": fixture_path,
        "status": "草稿",
        "note": "cutover-seed",
    }
    return samples_svc.create_item(payload, actor)


def stress_round(run_tag: str, workers: int = 8, actor: str = "cutover") -> dict[str, Any]:
    """同键并发抢入帧：只有一路可成功，其余必须以 409 冲突被串行驳回。"""
    from pathlib import Path
    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "good_frame.bin"
    sample = _find_or_create_sample(run_tag, str(fixture), actor)

    frame_no_prefix = "FRM-CUT-" + run_tag.replace("SMP-", "")
    results: list[dict[str, Any]] = []
    lock = threading.Lock()

    def attempt(idx: int) -> None:
        payload = {
            "frame_no": "%s-%02d" % (frame_no_prefix, idx),
            "sample_tag": run_tag,
            "magic_hex": MAGIC_MF.hex(),
            "payload_len": 20,
            "note": "cutover-contend",
        }
        try:
            frames_svc.create_item(payload, actor)
            outcome = "admitted"
        except GateError as exc:
            outcome = "conflict" if exc.http_status == 409 else "rejected"
        except Exception as exc:  # 任何逃逸异常都算失败，零失败不允许
            outcome = "error:" + type(exc).__name__
        with lock:
            results.append({"worker": idx, "outcome": outcome})

    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    admitted = sum(1 for r in results if r["outcome"] == "admitted")
    conflicts = sum(1 for r in results if r["outcome"] == "conflict")
    rejected = sum(1 for r in results if r["outcome"] == "rejected")
    errors = [r for r in results if r["outcome"].startswith("error")]

    with connect() as conn:
        frame_rows = conn.execute(
            "SELECT * FROM frame_parse WHERE sample_tag=?", (run_tag,)
        ).fetchall()
    frame_count = len(frame_rows)
    unique_frame_nos = {r["frame_no"] for r in frame_rows}
    edge_keys = [r["sample_tag"] for r in frame_rows]

    # 三硬指标。
    zero_fail = not errors
    pk_ok = frame_count == 1 and len(unique_frame_nos) == 1 and len(set(edge_keys)) == 1
    # 无吞单：每次尝试都有确定裁决（放行/冲突/拒），无一丢失；同一键至多放行一次。
    no_swallow = admitted <= 1 and (admitted + conflicts + rejected) == workers
    formal_ok = all(r["status"] == FORMAL_STATUS for r in frame_rows)
    passed = zero_fail and pk_ok and no_swallow and formal_ok

    summary = {
        "run_tag": run_tag,
        "workers": workers,
        "attempts": workers,
        "admitted": admitted,
        "conflicts": conflicts,
        "rejected": rejected,
        "errors": errors,
        "frame_rows": frame_count,
        "zero_fail": zero_fail,
        "pk_ok": pk_ok,
        "no_swallow": no_swallow,
        "formal_ok": formal_ok,
        "passed": passed,
        "ran_at": now_iso(),
    }

    conn = connect()
    try:
        begin_immediate(conn)
        conn.execute(
            "INSERT INTO gate_cutover(run_tag, attempts, admitted, conflicts, rejected, zero_fail, note, created_at)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (run_tag, float(workers), float(admitted), float(conflicts), float(rejected),
             1 if zero_fail else 0, "pk_ok=%s no_swallow=%s formal_ok=%s" % (pk_ok, no_swallow, formal_ok),
             now_iso()),
        )
        conn.commit()
    except Exception:
        rollback_safe(conn)
        raise
    finally:
        conn.close()
    metric_bump("cutover_runs")
    if passed:
        metric_bump("cutover_passed")
    return summary


def load_runs(limit: int = 20) -> list[dict[str, Any]]:
    """重载不吞单：新连接读回历次切流记录。"""
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM gate_cutover ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def bundle() -> dict[str, Any]:
    runs = load_runs()
    return {
        "title": "切流压测 · 第二目标",
        "runs": runs,
        "metrics": {
            "runs": len(runs),
            "all_zero_fail": all(bool(r["zero_fail"]) for r in runs) if runs else False,
            "last_passed": bool(runs[0]["zero_fail"]) if runs else False,
        },
    }
