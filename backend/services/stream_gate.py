# -*- coding: utf-8 -*-
"""流闸判定 · 坏头拒因 / 正帧现行 / 影子入帧。三面共用同一口径。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

# 坏头态：这些状态一律不得推进为正式帧，也不得被解压区认作可解压。
BAD_STATUS = ("坏魔数", "截断", "越界", "失败", "拒收")

# 现行口径：同一键只允许一套灯。升正后拒因灯熄，只亮可推进现行灯。
FORMAL_STATUS = "正式"


def is_bad(status: Any) -> bool:
    return str(status or "").strip() in BAD_STATUS


def classify_fixture(fixture_path: Any) -> dict[str, Any] | None:
    """按试档字节嗅探魔数。仅当文件实际存在且嗅探失败时判为坏头。"""
    if not fixture_path:
        return None
    fp = Path(str(fixture_path))
    if not fp.is_file():
        return None
    try:
        blob = fp.read_bytes()
    except OSError:
        return None
    from services.codec_core import sniff_magic

    sniff = sniff_magic(blob)
    if sniff.get("status") == "成功":
        return None
    return {"status": "坏魔数", "reason": str(sniff.get("reason") or "未知或损坏魔数")}


def rejection_note(note: str, reason: str) -> str:
    parts = [p for p in (str(note or "").strip(),) if p]
    parts.append("坏头拒因：" + reason)
    parts.append("坏头拒入帧")
    return " · ".join(parts)


def guard_note(note: str, reason: str) -> str:
    parts = [p for p in (str(note or "").strip(),) if p]
    parts.append(reason)
    return " · ".join(parts)
