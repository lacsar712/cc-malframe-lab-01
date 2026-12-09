# -*- coding: utf-8 -*-
"""流闸服务级回归:三面同拒、串行防双写、解压对账无假绿。"""
import threading
from pathlib import Path

import pytest

FIXTURES = Path(__file__).resolve().parents[1] / "backend" / "fixtures"
GOOD = str(FIXTURES / "good_frame.bin")
BAD = str(FIXTURES / "bad_magic.bin")


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setenv("MALFRAME_DATA", str(tmp_path))
    monkeypatch.setenv("LAB_FRONTEND", str(Path(__file__).resolve().parents[1] / "frontend"))
    import importlib
    import db
    importlib.reload(db)
    from seed import seed_data
    seed_data()
    from services import samples_svc
    from services import frames_svc
    from services import inflate_svc
    importlib.reload(samples_svc)
    importlib.reload(frames_svc)
    importlib.reload(inflate_svc)
    return samples_svc, frames_svc, inflate_svc


def _sample(svc, tag, fixture, status="草稿"):
    return svc.create_item({
        "sample_tag": tag,
        "blob_kind": "畸形流" if fixture == BAD else "原始流",
        "size_bytes": 24,
        "fixture_path": fixture,
        "status": status,
        "note": "t",
    }, "tester")


def _frame(svc, frame_no, tag, status="正式"):
    return svc.create_item({
        "frame_no": frame_no,
        "sample_tag": tag,
        "magic_hex": "4d463031",
        "payload_len": 20,
        "status": status,
        "note": "t",
    }, "tester")


def test_bad_head_three_faces_reject(lab):
    samples_svc, frames_svc, inflate_svc = lab
    item = _sample(samples_svc, "T-BAD-1", BAD)
    assert item["status"] == "坏魔数"
    assert "坏头拒因" in item["note"]
    with pytest.raises(ValueError, match="坏头拒入帧"):
        _frame(frames_svc, "T-FRM-1", "T-BAD-1")
    with pytest.raises(ValueError, match="帧边不存在|影子入帧"):
        inflate_svc.create_item({
            "job_no": "T-INF-1",
            "frame_no": "T-FRM-1",
            "algo": "zlib",
            "ratio": 1.5,
            "status": "试解",
            "note": "t",
        }, "tester")
    summary = inflate_svc.summarize()
    assert all(j["frame_no"] != "T-FRM-1" for j in summary["decompressible"]["jobs"])


def test_bad_head_refuses_writeback(lab):
    samples_svc, _, _ = lab
    item = _sample(samples_svc, "T-BAD-2", BAD)
    with pytest.raises(ValueError, match="拒绝回刷"):
        samples_svc.update_status(item["id"], "试解", "tester")


def test_good_flow_promotes_same_txn(lab):
    samples_svc, frames_svc, inflate_svc = lab
    _sample(samples_svc, "T-OK-1", GOOD)
    _frame(frames_svc, "T-FRM-OK1", "T-OK-1")
    samp = [r for r in samples_svc.list_items() if r["sample_tag"] == "T-OK-1"][0]
    assert samp["status"] == "正式"
    job = inflate_svc.create_item({
        "job_no": "T-INF-OK1",
        "frame_no": "T-FRM-OK1",
        "algo": "zlib",
        "ratio": 1.5,
        "status": "试解",
        "note": "t",
    }, "tester")
    assert job["frame_no"] == "T-FRM-OK1"
    keys = [j["frame_no"] for j in inflate_svc.summarize()["decompressible"]["jobs"]]
    assert "T-FRM-OK1" in keys


def test_concurrent_race_single_winner(lab):
    samples_svc, frames_svc, _ = lab
    _sample(samples_svc, "T-RACE", GOOD)
    results = []
    barrier = threading.Barrier(3)

    def racer(frame_no):
        barrier.wait()
        try:
            _frame(frames_svc, frame_no, "T-RACE")
            results.append("ok")
        except ValueError:
            results.append("reject")

    t1 = threading.Thread(target=racer, args=("T-FRM-RA",))
    t2 = threading.Thread(target=racer, args=("T-FRM-RB",))
    t1.start()
    t2.start()
    barrier.wait()
    t1.join()
    t2.join()
    assert sorted(results) == ["ok", "reject"]
    formal = [r for r in frames_svc.list_items() if r["sample_tag"] == "T-RACE" and r["status"] == "正式"]
    assert len(formal) == 1


def test_sample_turns_bad_cascades_edge(lab):
    samples_svc, frames_svc, inflate_svc = lab
    _sample(samples_svc, "T-CAS", GOOD)
    _frame(frames_svc, "T-FRM-CAS", "T-CAS")
    inflate_svc.create_item({
        "job_no": "T-INF-CAS",
        "frame_no": "T-FRM-CAS",
        "algo": "zlib",
        "ratio": 1.5,
        "status": "试解",
        "note": "t",
    }, "tester")
    samp = [r for r in samples_svc.list_items() if r["sample_tag"] == "T-CAS"][0]
    samples_svc.update_status(samp["id"], "坏魔数", "tester")
    frame = [r for r in frames_svc.list_items() if r["frame_no"] == "T-FRM-CAS"][0]
    assert frame["status"] == "失败"
    summary = inflate_svc.summarize()
    assert any(j["job_no"] == "T-INF-CAS" for j in summary["shadow_blocked"]["jobs"])
    assert all(j["job_no"] != "T-INF-CAS" for j in summary["decompressible"]["jobs"])
