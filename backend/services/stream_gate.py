# -*- coding: utf-8 -*-
"""流闸:坏头分类、正帧集合唯一读径、边键串行与跨表同事务。

三面同拒的公共口径:
- 入库写口/帧解析写口/解压写口共用 classify_stream 与 formal_frame_keys;
- 升正后入库详情与解压策略同读正帧集合,读集合不分叉;
- 坏头样本只读归档,帧边与解压单边键一律拒写。
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from db import connect

BAD_STATUSES = ("坏魔数", "截断", "越界", "失败")
BAD_HEAD = "坏魔数"

_LOCKS: dict[str, threading.Lock] = {}
_GUARD = threading.Lock()
# 进程内单写口:Waitress 多线程下所有写事务串行进入 BEGIN IMMEDIATE,
# 避免并发建事务互相抢锁超时(database is locked);锁序固定为 边键锁 -> 全局写锁,无环。
_WRITE_LOCK = threading.Lock()
_TXN_RETRIES = 4


def edge_lock(key: str) -> threading.Lock:
    """同一挂靠键的写口串行锁:两路会话抢入帧时强制串行,杜绝双写帧行。"""
    with _GUARD:
        return _LOCKS.setdefault(key, threading.Lock())


@contextmanager
def write_txn():
    """BEGIN IMMEDIATE 写事务:样本主档与帧挂靠边同事务,账实同源。

    进程内全局写锁把多线程写口串成单列;跨进程仍由 SQLite busy_timeout 兜底,
    偶发抢锁失败按 _TXN_RETRIES 退避重试,切流压测下不吞单。
    """
    import sqlite3
    import time

    with _WRITE_LOCK:
        last: Exception | None = None
        for attempt in range(_TXN_RETRIES):
            conn = connect()
            conn.isolation_level = None
            try:
                conn.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                conn.close()
                last = exc
                time.sleep(0.05 * (attempt + 1))
                continue
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
            return
        raise last  # type: ignore[misc]


def classify_stream(fixture_path: str) -> dict[str, Any]:
    """夹具流分类:坏魔数/截断/正流。坏头流给出拒因(坏头拒因)。"""
    from services.codec_core import parse_frame, sniff_magic

    fp = Path(fixture_path or "")
    if not fp.is_file():
        return {"verdict": BAD_HEAD, "reason": "试档不存在:" + str(fp)}
    blob = fp.read_bytes()
    sniff = sniff_magic(blob)
    if sniff.get("status") != "成功":
        return {"verdict": BAD_HEAD, "reason": str(sniff.get("reason") or "未知或损坏魔数")}
    if sniff.get("magic") == "MF01":
        pf = parse_frame(blob)
        if pf.get("status") != "成功":
            verdict = "截断" if "截断" in str(pf.get("reason")) else BAD_HEAD
            return {"verdict": verdict, "reason": str(pf.get("reason"))}
    return {"verdict": "正流", "reason": "", "magic": sniff.get("magic"), "kind": sniff.get("kind")}


def verify_formal_edge(sample: dict, magic_hex: str) -> str | None:
    """正帧边账实核验:试档实测须为可解析 MF01 正帧且魔数与申报一致。"""
    from services.codec_core import parse_frame, sniff_magic

    fp = Path(str(sample.get("fixture_path") or ""))
    if not fp.is_file():
        return "正帧核验失败:试档不可读"
    blob = fp.read_bytes()
    sniff = sniff_magic(blob)
    if sniff.get("status") != "成功" or sniff.get("magic") != "MF01":
        return "正帧核验失败:试档实测非MF01正帧(" + str(sniff.get("reason") or sniff.get("kind")) + ")"
    pf = parse_frame(blob)
    if pf.get("status") != "成功":
        return "正帧核验失败:" + str(pf.get("reason"))
    actual = blob[:4].hex()
    claimed = (magic_hex or "").strip().lower()
    if claimed and claimed != actual:
        return f"正帧核验失败:申报魔数{claimed}与实测{actual}不符"
    return None


def formal_frame_keys(conn=None) -> set[str]:
    """正帧集合(唯一读径):正式帧且样本主档非坏态。

    升正后入库详情、帧解析详情与解压策略同读此集合;
    影子入帧(坏头样本挂边)永不在集合内。
    """
    sql = (
        "SELECT f.frame_no AS frame_no FROM frame_parse f "
        "JOIN sample_inbound s ON s.sample_tag = f.sample_tag "
        "WHERE f.status='正式' AND s.status NOT IN ('坏魔数','截断','越界','失败')"
    )
    if conn is not None:
        return {r["frame_no"] for r in conn.execute(sql).fetchall()}
    with connect() as c:
        return {r["frame_no"] for r in c.execute(sql).fetchall()}


def sample_rows(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT sample_tag, status, note FROM sample_inbound ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def stream_switch_indicator(rows: list[dict]) -> dict[str, Any]:
    """切流指示:按入库时序分辨正帧流/坏头流并计切换次数。"""
    seq = ["坏头流" if str(r.get("status")) in BAD_STATUSES else "正帧流" for r in reversed(rows)]
    switches = sum(1 for a, b in zip(seq, seq[1:]) if a != b)
    return {
        "last": (seq[-1] if seq else "空"),
        "switches": switches,
        "good": seq.count("正帧流"),
        "bad": seq.count("坏头流"),
    }


def bad_head_rejects(rows: list[dict]) -> list[dict[str, str]]:
    """坏头拒因:坏魔数样本及其拒因(取自入库主档笔记,账实同源)。"""
    out: list[dict[str, str]] = []
    for r in rows:
        if str(r.get("status")) == BAD_HEAD:
            note = str(r.get("note") or "")
            reason = note.split(";", 1)[0] if note else "坏魔数"
            out.append({"sample_tag": str(r.get("sample_tag")), "reason": reason})
    return out
