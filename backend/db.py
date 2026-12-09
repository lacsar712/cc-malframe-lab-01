# -*- coding: utf-8 -*-
from __future__ import annotations
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DATA = Path(os.environ.get("MALFRAME_DATA") or "/data")
DB_PATH = DATA / "malframe.sqlite3"  # 兼容旧引用；实际路径以 _db_path() 动态解析为准

SCHEMA = """

CREATE TABLE IF NOT EXISTS sample_inbound(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  sample_tag TEXT NOT NULL,
  blob_kind TEXT NOT NULL,
  size_bytes REAL NOT NULL,
  fixture_path TEXT,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS frame_parse(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  frame_no TEXT NOT NULL,
  sample_tag TEXT NOT NULL,
  magic_hex TEXT NOT NULL,
  payload_len REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS inflate_job(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_no TEXT NOT NULL,
  frame_no TEXT NOT NULL,
  algo TEXT NOT NULL,
  ratio REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS archive_expand(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  arc_no TEXT NOT NULL,
  job_no TEXT NOT NULL,
  inner_count REAL NOT NULL,
  depth REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS checksum_verify(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chk_no TEXT NOT NULL,
  arc_no TEXT NOT NULL,
  algo TEXT NOT NULL,
  expect_hex TEXT NOT NULL,
  got_hex TEXT NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS fight_report(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  rpt_no TEXT NOT NULL,
  chk_no TEXT NOT NULL,
  score REAL NOT NULL,
  verdict TEXT NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS release_sign(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  rel_no TEXT NOT NULL,
  rpt_no TEXT NOT NULL,
  signer TEXT NOT NULL,
  seal TEXT NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL,
  password TEXT NOT NULL,
  role TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  table_name TEXT, row_id INTEGER, action TEXT, detail TEXT, actor TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS gate_metric(
  metric TEXT PRIMARY KEY,
  value REAL NOT NULL,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS gate_cutover(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_tag TEXT NOT NULL,
  attempts REAL NOT NULL,
  admitted REAL NOT NULL,
  conflicts REAL NOT NULL,
  rejected REAL NOT NULL,
  zero_fail INTEGER NOT NULL,
  note TEXT,
  created_at TEXT
);
"""

# 边键/业务单号唯一索引：并发抢入的数据库级兜底，主键不撞、边键不撕裂。
UNIQUE_INDEXES = [
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_sample_tag ON sample_inbound(sample_tag)",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_frame_sample ON frame_parse(sample_tag)",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_frame_no ON frame_parse(frame_no)",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_job_no ON inflate_job(job_no)",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_arc_no ON archive_expand(arc_no)",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_chk_no ON checksum_verify(chk_no)",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_rpt_no ON fight_report(rpt_no)",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_rel_no ON release_sign(rel_no)",
]


def _data_dir() -> Path:
    # 每次连接时解析，便于测试通过环境变量切换数据目录，也避免导入期固化路径。
    return Path(os.environ.get("MALFRAME_DATA") or "/data")


def _db_path() -> Path:
    return _data_dir() / "malframe.sqlite3"


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    _data_dir().mkdir(parents=True, exist_ok=True)
    # isolation_level=None：事务由写口显式 BEGIN IMMEDIATE 控制，串行化并发写。
    conn = sqlite3.connect(_db_path(), timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=8000")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def begin_immediate(conn: sqlite3.Connection) -> None:
    """抢库级写锁：两路并发写口在此排队，杜绝双写。"""
    conn.execute("BEGIN IMMEDIATE")


def rollback_safe(conn: sqlite3.Connection) -> None:
    """幂等回滚：内层已回滚后外层兜底不再报错（事务可能已结束）。"""
    try:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
    except sqlite3.Error:
        pass


def ensure_db() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)
        for ddl in UNIQUE_INDEXES:
            conn.execute(ddl)
        conn.commit()


def audit(table: str, row_id: int, action: str, detail: str, actor: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO audit_log(table_name, row_id, action, detail, actor, created_at) VALUES (?,?,?,?,?,?)",
            (table, row_id, action, detail, actor, now_iso()),
        )
        conn.commit()


def metric_bump(name: str, delta: int = 1) -> None:
    """切流计数（独立事务落盘，主写事务回滚不影响计数留痕）。"""
    with connect() as conn:
        conn.execute(
            "INSERT INTO gate_metric(metric, value, updated_at) VALUES(?, ?, ?) "
            "ON CONFLICT(metric) DO UPDATE SET value=value+excluded.value, updated_at=excluded.updated_at",
            (name, float(delta), now_iso()),
        )
        conn.commit()


def metric_get_all() -> dict[str, float]:
    with connect() as conn:
        rows = conn.execute("SELECT metric, value FROM gate_metric").fetchall()
    return {r["metric"]: r["value"] for r in rows}
