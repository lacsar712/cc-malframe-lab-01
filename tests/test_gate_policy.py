# -*- coding: utf-8 -*-
"""坏头门闩 · 三面同拒、串行入帧、解压假绿、切流第二目标。"""
import threading

import pytest

from db import connect
from services.gate_policy import GateError, LAMP_ADVANCE, LAMP_REJECT, reconcile, sample_gate


def _good_sample(lab, tag="SMP-GOOD"):
    return lab["samples_svc"].create_item({
        "sample_tag": tag,
        "blob_kind": "标准流",
        "size_bytes": 28,
        "fixture_path": str(lab["fixtures"] / "good_frame.bin"),
        "status": "草稿",
    }, "pytest")


# ---------- 失败测甲：坏头键禁止落正式帧主行/边键 ----------

def test_bad_magic_sample_gate_is_reject(lab):
    with connect() as conn:
        row = conn.execute("SELECT * FROM sample_inbound WHERE sample_tag='SMP-BADMAG'").fetchone()
    gate = sample_gate(dict(row))
    assert gate["lamp"] == LAMP_REJECT
    assert gate["advanceable"] is False
    assert "嗅探拒因" in gate["reason"] and "帧解析拒因" in gate["reason"]


def test_failure_a_bad_magic_frame_write_is_refused_and_leaves_no_row(lab):
    frames = lab["frames_svc"]
    with connect() as conn:
        before = conn.execute("SELECT COUNT(*) c FROM frame_parse").fetchone()["c"]
        edge_before = conn.execute(
            "SELECT COUNT(*) c FROM frame_parse WHERE sample_tag='SMP-BADMAG'"
        ).fetchone()["c"]
    assert edge_before == 0

    with pytest.raises(GateError) as ei:
        frames.create_item({
            "frame_no": "FRM-BAD",
            "sample_tag": "SMP-BADMAG",
            "magic_hex": "4d463031",
            "payload_len": 16,
        }, "pytest")
    assert ei.value.http_status == 400
    assert "坏魔数" in ei.value.reason

    with connect() as conn:
        after = conn.execute("SELECT COUNT(*) c FROM frame_parse").fetchone()["c"]
        edge_after = conn.execute(
            "SELECT COUNT(*) c FROM frame_parse WHERE sample_tag='SMP-BADMAG'"
        ).fetchone()["c"]
        sample_still_bad = conn.execute(
            "SELECT status FROM sample_inbound WHERE sample_tag='SMP-BADMAG'"
        ).fetchone()["status"]

    # 正式帧主行不增、帧挂靠边键不写、样本坏头未清。
    assert after == before
    assert edge_after == 0
    assert sample_still_bad == "坏魔数"


def test_failure_a_rejected_frame_does_not_carry_formal_badge(lab):
    with pytest.raises(GateError):
        lab["frames_svc"].create_item({
            "frame_no": "FRM-BAD2", "sample_tag": "SMP-BADMAG",
            "magic_hex": "4d463031", "payload_len": 16,
        }, "pytest")
    recon = reconcile()
    assert recon["counts"]["frames_shadow"] == 0
    bad_lamp = [l for l in recon["lamps"] if l["sample_tag"] == "SMP-BADMAG"][0]
    assert bad_lamp["lamp"] == LAMP_REJECT


def test_truncated_and_failed_samples_are_also_rejected(lab):
    recon = reconcile()
    rejected = {l["sample_tag"] for l in recon["lamps"] if l["lamp"] == LAMP_REJECT}
    assert {"SMP-BADMAG", "SMP-TRUNC", "SMP-FAIL"} <= rejected


def test_forged_magic_hex_cannot_bypass_gate(lab):
    _good_sample(lab)
    with pytest.raises(GateError):
        lab["frames_svc"].create_item({
            "frame_no": "FRM-FORGE", "sample_tag": "SMP-GOOD",
            "magic_hex": "deadbeef", "payload_len": 20,
        }, "pytest")


def test_missing_sample_edge_key_refused(lab):
    with pytest.raises(GateError) as ei:
        lab["frames_svc"].create_item({
            "frame_no": "FRM-NOKEY", "sample_tag": "SMP-NOPE",
            "magic_hex": "4d463031", "payload_len": 20,
        }, "pytest")
    assert "边键" in ei.value.reason


# ---------- 升正：放行后只亮可推进，坏头徽与正帧徽禁并写 ----------

def test_good_frame_admission_writes_single_formal_row(lab):
    _good_sample(lab)
    item = lab["frames_svc"].create_item({
        "frame_no": "FRM-02", "sample_tag": "SMP-GOOD",
        "magic_hex": "4d463031", "payload_len": 20,
    }, "pytest")
    assert item["status"] == "正式"
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM frame_parse WHERE sample_tag='SMP-GOOD'"
        ).fetchall()
    assert len(rows) == 1
    recon = reconcile()
    lamp = [l for l in recon["lamps"] if l["sample_tag"] == "SMP-GOOD"][0]
    assert lamp["lamp"] == LAMP_ADVANCE
    assert recon["consistent"] is True


def test_bad_key_cannot_be_promoted_to_formal(lab):
    # seed 的 FRM-01 挂在 SMP-DRAFT（好键）；坏键上根本没有帧行可升正，
    # 人工建帧已被门闩拒；若直接改库造影子帧，update_status 升正也必须拒。
    with connect() as conn:
        conn.execute(
            "INSERT INTO frame_parse(frame_no, sample_tag, magic_hex, payload_len, status, note, actor, created_at, updated_at)"
            " VALUES('FRM-SHADOW','SMP-BADMAG','58583939',16,'草稿','shadow','pytest','t','t')"
        )
        conn.commit()
        row_id = conn.execute(
            "SELECT id FROM frame_parse WHERE frame_no='FRM-SHADOW'"
        ).fetchone()["id"]
    with pytest.raises(GateError):
        lab["frames_svc"].update_status(row_id, "正式", "pytest")
    recon = reconcile()
    shadow = [s for s in recon["shadow_frames"] if s["frame_no"] == "FRM-SHADOW"]
    assert shadow and shadow[0]["lamp"] == LAMP_REJECT


# ---------- 失败测乙：解压策略不得把坏头/影子渲成假绿 ----------

def test_failure_b_ghost_frame_inflate_refused(lab):
    with pytest.raises(GateError) as ei:
        lab["inflate_svc"].create_item({
            "job_no": "INF-GHOST", "frame_no": "FRM-DOES-NOT-EXIST",
            "algo": "zlib", "ratio": 1.0,
        }, "pytest")
    assert "幽灵帧" in ei.value.reason
    with connect() as conn:
        n = conn.execute("SELECT COUNT(*) c FROM inflate_job").fetchone()["c"]
    assert n == 1  # 仅 seed 的 INF-01


def test_failure_b_shadow_inflate_shows_red_not_green(lab):
    # 直接造一条影子帧（坏头键）+ 解压单，对账必须标红，绝不假绿。
    with connect() as conn:
        conn.execute(
            "INSERT INTO frame_parse(frame_no, sample_tag, magic_hex, payload_len, status, note, actor, created_at, updated_at)"
            " VALUES('FRM-SHADOW','SMP-BADMAG','58583939',16,'正式','shadow','pytest','t','t')"
        )
        conn.execute(
            "INSERT INTO inflate_job(job_no, frame_no, algo, ratio, status, note, actor, created_at, updated_at)"
            " VALUES('INF-SHADOW','FRM-SHADOW','zlib',1.0,'进行中','ghost','pytest','t','t')"
        )
        conn.commit()
    recon = reconcile()
    assert any(j["job_no"] == "INF-SHADOW" and j["lamp"] == LAMP_REJECT for j in recon["job_lamps"])
    assert any(g["job_no"] == "INF-SHADOW" for g in recon["ghost_jobs"])
    assert recon["consistent"] is False
    assert recon["mismatches"], "账实撕裂必须显式列出"

    # 解压列表接口同样呈红，不允许可推进假绿。
    items = lab["inflate_svc"].list_items()
    row = [i for i in items if i["job_no"] == "INF-SHADOW"][0]
    assert row["gate"]["lamp"] == LAMP_REJECT
    assert row["gate"]["advanceable"] is False


def test_inflate_write_gate_blocks_bad_origin_even_with_formal_row(lab):
    # 即使坏头键上存在（违规写入的）正式帧，解压写口仍以源头实测拒。
    with connect() as conn:
        conn.execute(
            "INSERT INTO frame_parse(frame_no, sample_tag, magic_hex, payload_len, status, note, actor, created_at, updated_at)"
            " VALUES('FRM-BADF','SMP-BADMAG','58583939',16,'正式','x','pytest','t','t')"
        )
        conn.commit()
    with pytest.raises(GateError) as ei:
        lab["inflate_svc"].create_item({
            "job_no": "INF-BAD", "frame_no": "FRM-BADF",
            "algo": "zlib", "ratio": 1.0,
        }, "pytest")
    assert "坏头" in ei.value.reason


def test_good_chain_inflate_admitted_and_green(lab):
    _good_sample(lab)
    lab["frames_svc"].create_item({
        "frame_no": "FRM-02", "sample_tag": "SMP-GOOD",
        "magic_hex": "4d463031", "payload_len": 20,
    }, "pytest")
    job = lab["inflate_svc"].create_item({
        "job_no": "INF-02", "frame_no": "FRM-02",
        "algo": "zlib", "ratio": 2.0,
    }, "pytest")
    assert job["job_no"] == "INF-02"
    row = [i for i in lab["inflate_svc"].list_items() if i["job_no"] == "INF-02"][0]
    assert row["gate"]["lamp"] == LAMP_ADVANCE


# ---------- 争用失败测：两路会话抢同一坏头键/好键 ----------

def test_contention_bad_key_two_sessions_both_refused(lab):
    errors = []
    barrier = threading.Barrier(2)

    def contend(idx):
        barrier.wait()
        try:
            lab["frames_svc"].create_item({
                "frame_no": f"FRM-RACE-BAD-{idx}",
                "sample_tag": "SMP-BADMAG",
                "magic_hex": "4d463031",
                "payload_len": 16,
            }, "pytest")
        except GateError as e:
            errors.append(e)
        except Exception as e:  # 任何逃逸都是失败
            errors.append(e)

    t1 = threading.Thread(target=contend, args=(1,))
    t2 = threading.Thread(target=contend, args=(2,))
    t1.start(); t2.start(); t1.join(); t2.join()

    assert len(errors) == 2
    with connect() as conn:
        n = conn.execute(
            "SELECT COUNT(*) c FROM frame_parse WHERE sample_tag='SMP-BADMAG'"
        ).fetchone()["c"]
    assert n == 0


def test_contention_good_key_serialized_single_row(lab):
    _good_sample(lab)
    outcomes = []
    barrier = threading.Barrier(6)
    lock = threading.Lock()

    def contend(idx):
        barrier.wait()
        try:
            lab["frames_svc"].create_item({
                "frame_no": f"FRM-RACE-{idx:02d}",
                "sample_tag": "SMP-GOOD",
                "magic_hex": "4d463031",
                "payload_len": 20,
            }, "pytest")
            with lock:
                outcomes.append("admitted")
        except GateError as e:
            with lock:
                outcomes.append("conflict" if e.http_status == 409 else "rejected")
        except Exception as e:
            with lock:
                outcomes.append("error:" + type(e).__name__)

    threads = [threading.Thread(target=contend, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert outcomes.count("admitted") == 1
    assert outcomes.count("conflict") == 5
    assert not [o for o in outcomes if o.startswith("error")]
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM frame_parse WHERE sample_tag='SMP-GOOD'"
        ).fetchall()
    assert len(rows) == 1
    assert rows[0]["status"] == "正式"


def test_duplicate_sample_tag_rejected_409(lab):
    _good_sample(lab, "SMP-DUP")
    with pytest.raises(GateError) as ei:
        _good_sample(lab, "SMP-DUP")
    assert ei.value.http_status == 409


# ---------- 三面对账 ----------

def test_three_faces_share_one_lamp_source(lab):
    _good_sample(lab)
    lab["frames_svc"].create_item({
        "frame_no": "FRM-02", "sample_tag": "SMP-GOOD",
        "magic_hex": "4d463031", "payload_len": 20,
    }, "pytest")
    recon = lab["mal_gate"].gate_reconcile()
    snap = lab["mal_gate"].snapshot()
    # snapshot.gate 与 reconcile 同源
    assert snap["gate"]["counts"] == recon["counts"]
    # 入库列表徽标
    samples = {s["sample_tag"]: s["gate"] for s in lab["samples_svc"].list_items()}
    assert samples["SMP-BADMAG"]["lamp"] == LAMP_REJECT
    assert samples["SMP-GOOD"]["lamp"] == LAMP_ADVANCE
    # 同键不会并亮两套灯
    for lamp in recon["lamps"]:
        assert lamp["lamp"] in (LAMP_REJECT, LAMP_ADVANCE)
    assert recon["consistent"] is True


def test_triage_lists_bad_head_and_ghost_items(lab):
    with connect() as conn:
        conn.execute(
            "INSERT INTO frame_parse(frame_no, sample_tag, magic_hex, payload_len, status, note, actor, created_at, updated_at)"
            " VALUES('FRM-SHADOW','SMP-BADMAG','58583939',16,'正式','x','pytest','t','t')"
        )
        conn.execute(
            "INSERT INTO inflate_job(job_no, frame_no, algo, ratio, status, note, actor, created_at, updated_at)"
            " VALUES('INF-SHADOW','FRM-SHADOW','zlib',1.0,'进行中','x','pytest','t','t')"
        )
        conn.commit()
    triage = lab["mal_gate"].triage()
    kinds = {i["kind"] for i in triage["items"]}
    assert "坏头拒因" in kinds
    assert "影子入帧" in kinds
    assert "解压假绿" in kinds
    assert "账实撕裂" in kinds


# ---------- 切流压测（第二目标）----------

def test_cutover_stress_zero_fail_pk_no_swallow(lab):
    run = lab["cutover_svc"].stress_round("SMP-CUT", workers=12)
    assert run["zero_fail"] is True
    assert run["pk_ok"] is True
    assert run["no_swallow"] is True
    assert run["formal_ok"] is True
    assert run["passed"] is True
    assert run["admitted"] == 1
    assert run["conflicts"] == 11
    assert run["frame_rows"] == 1


def test_cutover_runs_persist_across_connections(lab):
    lab["cutover_svc"].stress_round("SMP-CUT", workers=4)
    lab["cutover_svc"].stress_round("SMP-CUT", workers=4)  # 第二轮：键已存在，全部冲突
    runs = lab["cutover_svc"].load_runs()
    assert len(runs) == 2
    # 第二轮没有吞单：admitted=0，conflicts=4，帧行始终 1
    assert runs[1]["admitted"] == 1  # 第一轮
    with connect() as conn:
        n = conn.execute(
            "SELECT COUNT(*) c FROM frame_parse WHERE sample_tag='SMP-CUT'"
        ).fetchone()["c"]
    assert n == 1


def test_cutover_repeated_runs_all_zero_failure(lab):
    for _ in range(5):
        run = lab["cutover_svc"].stress_round("SMP-CUT", workers=8)
        assert run["passed"] is True
    bundle = lab["cutover_svc"].bundle()
    assert bundle["metrics"]["runs"] == 5
    assert bundle["metrics"]["all_zero_fail"] is True
