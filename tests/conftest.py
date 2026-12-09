# -*- coding: utf-8 -*-
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


@pytest.fixture()
def lab(tmp_path, monkeypatch):
    monkeypatch.setenv("MALFRAME_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("LAB_FRONTEND", str(BACKEND.parent / "frontend"))
    from db import ensure_db
    from seed import seed_data

    ensure_db()
    seed_data()

    from services import frames_svc, inflate_svc, samples_svc, cutover_svc, mal_gate
    from services import gate_policy
    return {
        "frames_svc": frames_svc,
        "inflate_svc": inflate_svc,
        "samples_svc": samples_svc,
        "cutover_svc": cutover_svc,
        "mal_gate": mal_gate,
        "gate_policy": gate_policy,
        "fixtures": BACKEND / "fixtures",
    }
