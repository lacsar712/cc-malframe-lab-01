# -*- coding: utf-8 -*-
"""SMP-BAD 坏头偷入帧事故 · 夹具复现 / 切流压测 / 五页账实核对。

用法:
  python tests/incident_smp_bad.py repro    # 失败测甲/乙 + 争用失败测(见红/救绿)
  python tests/incident_smp_bad.py stress   # 切流压测:连续零失败、主键不撞、重载不吞单
  python tests/incident_smp_bad.py accept   # 入库→帧解析→解压→归档→校验 五页账实核对
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import threading
import time
import urllib.request
import urllib.error

BASE = "http://127.0.0.1:15000"
FIX_BAD = "/workspace/backend/fixtures/bad_magic.bin"
FIX_GOOD = "/workspace/backend/fixtures/good_frame.bin"
DB_PATH = "/tmp/mfdata/malframe.sqlite3"

LOG: list[str] = []


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    LOG.append(line)
    print(line, flush=True)


class Client:
    """一路会话(独立 token)。"""

    def __init__(self, name: str):
        self.name = name
        self.token = self._login()

    def _login(self) -> str:
        st, body = self._raw("POST", "/api/login", {"username": "admin", "password": "admin123"}, None)
        assert st == 200, f"{self.name} 登录失败: {st} {body}"
        return body["token"]

    def _raw(self, method: str, path: str, payload, token):
        req = urllib.request.Request(BASE + path, method=method)
        req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("X-Malframe-Token", token)
        data = json.dumps(payload).encode() if payload is not None else None
        try:
            with urllib.request.urlopen(req, data=data, timeout=15) as resp:
                return resp.status, json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read().decode())
            except Exception:
                return e.code, {}

    def get(self, path: str):
        return self._raw("GET", path, None, self.token)

    def post(self, path: str, payload: dict):
        return self._raw("POST", path, payload, self.token)


def dbq(sql: str, args=()):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()


def mk_sample(c: Client, tag: str, fixture: str, kind: str, status: str = "草稿"):
    return c.post("/api/samples", {
        "sample_tag": tag, "blob_kind": kind, "size_bytes": 24,
        "fixture_path": fixture, "status": status, "note": "incident-harness",
    })


def mk_frame(c: Client, frame_no: str, tag: str, magic: str, status: str = "正式"):
    return c.post("/api/frames", {
        "frame_no": frame_no, "sample_tag": tag, "magic_hex": magic,
        "payload_len": 16, "status": status, "note": "incident-harness",
    })


def mk_inflate(c: Client, job_no: str, frame_no: str, status: str = "试解"):
    return c.post("/api/inflate", {
        "job_no": job_no, "frame_no": frame_no, "algo": "zlib",
        "ratio": 1.5, "status": status, "note": "incident-harness",
    })


# ---------------------------------------------------------------- repro
def phase_repro(run: str) -> int:
    """失败测甲/测乙/争用失败测。任一红则退出码 1。"""
    reds: list[str] = []
    c1, c2 = Client("会话A"), Client("会话B")

    log("== 夹具复现:SMP-BAD 坏头流入库 ==")
    tag = f"SMP-BAD-{run}"
    st, samp = mk_sample(c1, tag, FIX_BAD, "畸形流")
    assert st == 200, f"样本入库失败 {st} {samp}"
    samp_status = samp["item"]["status"]
    log(f"样本 {tag} 入库后状态={samp_status}")

    log("== 失败测甲:坏头样本抢建正式帧(帧解析写口) ==")
    frm = f"FRM-BAD-{run}"
    st, fr = mk_frame(c1, frm, tag, "58583939", "正式")
    frame_row_landed = st == 200
    if frame_row_landed:
        reds.append("测甲红:坏魔数样本被写入正式帧解析")
        log(f"  RED 帧解析写口放行坏头: {frm} 已落正式帧行")
    else:
        log(f"  GREEN 帧解析写口拒坏头: {fr.get('error')}")

    rows = dbq("SELECT status FROM sample_inbound WHERE sample_tag=?", (tag,))
    frows = dbq("SELECT frame_no, status FROM frame_parse WHERE sample_tag=?", (tag,))
    sample_still_bad = rows and rows[0]["status"] in ("坏魔数", "截断", "越界", "失败")
    formal_frame = [r for r in frows if r["status"] == "正式"]
    if formal_frame and sample_still_bad:
        reds.append("测甲红(账实撕裂):正帧行已落而样本仍坏头,边键已写上")
        log(f"  RED 账实撕裂: 样本状态={rows[0]['status']} 但正式帧边={formal_frame}")
    elif formal_frame:
        log(f"  帧行已落且样本被回刷={rows[0]['status'] if rows else '?'} (坏头被正帧徽标并写)")
        reds.append("测甲红:坏头与正帧两套徽标并写")
    else:
        log(f"  GREEN 无正式帧边,样本状态={rows[0]['status'] if rows else '?'}")

    log("== 失败测乙:解压进度策略对账坏头入帧 ==")
    job = f"INF-BAD-{run}"
    st, ij = mk_inflate(c1, job, frm)
    shadow_job_landed = st == 200
    if shadow_job_landed:
        reds.append("测乙红:影子入帧被当成可挂靠正式边,解压单已落")
        log(f"  RED 解压写口放行影子帧: {job}")
    else:
        log(f"  GREEN 解压写口拒影子帧: {ij.get('error')}")
    st, summary = c1.get("/api/inflate/summary")
    decomp = (summary.get("decompressible") or {})
    fake_green = [j for j in (decomp.get("jobs") or []) if j.get("frame_no") == frm]
    if fake_green:
        reds.append("测乙红:解压策略把坏头入帧渲成可解压假绿")
        log(f"  RED 假绿齐套灯: {fake_green}")
    elif shadow_job_landed:
        st, items = c1.get("/api/inflate")
        mine = [i for i in items.get("items", []) if i.get("job_no") == job]
        if mine and not summary.get("shadow_blocked"):
            reds.append("测乙红:影子解压单在仓但策略区无阻断标记(残留挂靠影子)")
            log("  RED 策略区残留挂靠影子,无对账阻断")
        else:
            log(f"  GREEN 影子单已被对账标记: shadow_blocked={summary.get('shadow_blocked')}")
    else:
        log(f"  GREEN 解压策略区无坏头假绿 (decompressible={decomp.get('count')})")

    log("== 争用失败测:两路会话抢 SMP-BAD 入帧 ==")
    tag2 = f"SMP-BAD-RACE-{run}"
    st, s2 = mk_sample(c1, tag2, FIX_BAD, "畸形流")
    assert st == 200, f"争用样本入库失败 {s2}"
    results: list[tuple[str, int, dict]] = []
    barrier = threading.Barrier(3)

    def race(cli: Client, who: str, frame_no: str):
        barrier.wait()
        st_, body = mk_frame(cli, frame_no, tag2, "58583939", "正式")
        results.append((who, st_, body))

    t1 = threading.Thread(target=race, args=(c1, "会话A·帧解析写口", f"FRM-RACE-A-{run}"))
    t2 = threading.Thread(target=race, args=(c2, "会话B·帧解析写口", f"FRM-RACE-B-{run}"))
    t1.start(); t2.start(); barrier.wait(); t1.join(); t2.join()
    for who, st_, body in results:
        log(f"  {who} -> HTTP {st_} {json.dumps(body, ensure_ascii=False)[:120]}")
    edge_rows = dbq("SELECT frame_no, status FROM frame_parse WHERE sample_tag=?", (tag2,))
    formal_edges = [r for r in edge_rows if r["status"] == "正式"]
    ok_writes = sum(1 for _, st_, _ in results if st_ == 200)
    if len(formal_edges) > 1 or (ok_writes > 1 and len(formal_edges) != 1):
        reds.append(f"争用红:两路并发双写帧行,边键撕裂(正式边{len(formal_edges)}条)")
        log(f"  RED 双写帧行: {edge_rows}")
    elif formal_edges:
        reds.append("争用红:坏头样本仍被抢入正式帧")
        log(f"  RED 坏头抢入帧成功: {edge_rows}")
    else:
        log(f"  GREEN 两路并发均被串行拒止,无帧行撕裂 (边={edge_rows})")

    log("== 争用失败测(写口对撞):入库写口 vs 帧解析写口 ==")
    tag3 = f"SMP-X-{run}"
    results2: list[tuple[str, int]] = []
    barrier2 = threading.Barrier(3)

    def race_sample():
        barrier2.wait()
        st_, _ = mk_sample(c1, tag3, FIX_BAD, "畸形流")
        results2.append(("入库写口", st_))

    def race_frame():
        barrier2.wait()
        st_, _ = mk_frame(c2, f"FRM-X-{run}", tag3, "58583939", "正式")
        results2.append(("帧解析写口", st_))

    t1 = threading.Thread(target=race_sample)
    t2 = threading.Thread(target=race_frame)
    t1.start(); t2.start(); barrier2.wait(); t1.join(); t2.join()
    log(f"  对撞结果: {results2}")
    xrows = dbq("SELECT frame_no, status FROM frame_parse WHERE sample_tag=?", (tag3,))
    xformal = [r for r in xrows if r["status"] == "正式"]
    srow = dbq("SELECT status FROM sample_inbound WHERE sample_tag=?", (tag3,))
    if xformal and srow and srow[0]["status"] in ("坏魔数", "截断", "越界", "失败"):
        reds.append("争用红:写口对撞下坏头仍落正式帧边")
        log(f"  RED 对撞撕裂: 样本={srow[0]['status']} 帧边={xformal}")
    else:
        log(f"  GREEN 对撞无撕裂: 样本={srow[0]['status'] if srow else '?'} 帧边={xrows}")

    log(f"== 复现阶段汇总: {'RED ' + str(len(reds)) + ' 处' if reds else 'ALL GREEN'} ==")
    for r in reds:
        log(f"  {r}")
    return 1 if reds else 0


# ---------------------------------------------------------------- stress
def phase_stress(run: str, rounds: int) -> int:
    """切流压测:正帧流/坏头流交替切换。零失败、主键不撞、重载不吞单。"""
    c1, c2 = Client("压测A"), Client("压测B")
    fails: list[str] = []
    good_tags: list[str] = []
    bad_tags: list[str] = []
    log(f"== 切流压测 {rounds} 轮(正帧流<->坏头流交替,双会话并发) ==")
    for i in range(rounds):
        gtag, btag = f"SMP-OK-{run}-{i}", f"SMP-BAD-{run}-{i}"
        gfra = f"FRM-OK-{run}-{i}"
        out: dict[str, tuple[int, dict]] = {}
        barrier = threading.Barrier(3)

        def good_flow():
            barrier.wait()
            st1, _ = mk_sample(c1, gtag, FIX_GOOD, "原始流")
            st2, fr = (mk_frame(c1, gfra, gtag, "4d463031", "正式") if st1 == 200 else (st1, {}))
            out["good"] = (st2, fr)

        def bad_flow():
            barrier.wait()
            st1, _ = mk_sample(c2, btag, FIX_BAD, "畸形流")
            st2, fr = (mk_frame(c2, f"FRM-BAD-{run}-{i}", btag, "58583939", "正式") if st1 == 200 else (st1, {}))
            out["bad"] = (st2, fr)

        t1 = threading.Thread(target=good_flow)
        t2 = threading.Thread(target=bad_flow)
        t1.start(); t2.start(); barrier.wait(); t1.join(); t2.join()

        gst, _ = out["good"]
        bst, bbody = out["bad"]
        if gst != 200:
            fails.append(f"轮{i}:正帧流写入失败 HTTP {gst} {out['good'][1]}")
        else:
            good_tags.append(gtag)
        if bst == 200:
            fails.append(f"轮{i}:坏头流未被拒(HTTP 200 写入正式帧)")
        elif bst != 400:
            fails.append(f"轮{i}:坏头流拒因异常 HTTP {bst} {bbody}")
        else:
            bad_tags.append(btag)
        if i % 10 == 0 or i == rounds - 1:
            log(f"  轮{i}: 正帧流={gst} 坏头流拒={bst} 拒因={str(bbody.get('error'))[:40]}")

    log("== 重载核对(重载不吞单、主键不撞) ==")
    st, summary = c1.get("/api/samples/summary")
    st2, fsum = c1.get("/api/frames/summary")
    log(f"  样本汇总 total={summary.get('total')} 帧汇总 total={fsum.get('total')} 正帧计数={fsum.get('formal_count')}")
    dup = dbq("SELECT frame_no, COUNT(*) c FROM frame_parse GROUP BY frame_no HAVING c>1")
    if dup:
        fails.append(f"主键撞:frame_no 重复 {dup}")
    torn = dbq(
        "SELECT f.frame_no FROM frame_parse f JOIN sample_inbound s ON s.sample_tag=f.sample_tag "
        "WHERE f.status='正式' AND s.status IN ('坏魔数','截断','越界','失败')"
    )
    if torn:
        fails.append(f"账实撕裂:坏头样本挂正式帧边 {torn}")
    missing = [t for t in good_tags if not dbq("SELECT 1 FROM frame_parse WHERE sample_tag=? AND status='正式'", (t,))]
    if missing:
        fails.append(f"重载吞单:{len(missing)} 条正帧流缺正式帧边 例={missing[:3]}")
    leaked = [t for t in bad_tags if dbq("SELECT 1 FROM frame_parse WHERE sample_tag=?", (t,))]
    if leaked:
        fails.append(f"坏头漏入帧:{len(leaked)} 条 例={leaked[:3]}")
    log(f"  正帧流 {len(good_tags)}/{rounds} 落边,坏头流 {len(bad_tags)}/{rounds} 被拒")

    log("== 好样双路抢正(串行证明:同一样本两会话抢正式帧) ==")
    for k in range(3):
        rtag = f"SMP-RACEOK-{run}-{k}"
        st, _ = mk_sample(c1, rtag, FIX_GOOD, "原始流")
        if st != 200:
            fails.append(f"好样{k}:入库失败")
            continue
        res: list[int] = []
        barrier = threading.Barrier(3)

        def race_good(cli: Client, frame_no: str):
            barrier.wait()
            st_, _ = mk_frame(cli, frame_no, rtag, "4d463031", "正式")
            res.append(st_)

        t1 = threading.Thread(target=race_good, args=(c1, f"FRM-RO-A-{run}-{k}"))
        t2 = threading.Thread(target=race_good, args=(c2, f"FRM-RO-B-{run}-{k}"))
        t1.start(); t2.start(); barrier.wait(); t1.join(); t2.join()
        edges = dbq("SELECT frame_no FROM frame_parse WHERE sample_tag=? AND status='正式'", (rtag,))
        ok_n = sum(1 for s_ in res if s_ == 200)
        log(f"  好样{k}: 两路状态={sorted(res)} 正式边={len(edges)}条 {edges}")
        if ok_n != 1 or len(edges) != 1:
            fails.append(f"好样{k}串行失败:成功{ok_n}路/边{len(edges)}条(双写帧行)")
    log("== 同键对撞(主键不撞:同一frame_no两会话抢写) ==")
    ktag = f"SMP-RACEKEY-{run}"
    st, _ = mk_sample(c1, ktag, FIX_GOOD, "原始流")
    res2: list[int] = []
    barrier2 = threading.Barrier(3)

    def race_key(cli: Client):
        barrier2.wait()
        st_, _ = mk_frame(cli, f"FRM-KEY-{run}", ktag, "4d463031", "正式")
        res2.append(st_)

    t1 = threading.Thread(target=race_key, args=(c1,))
    t2 = threading.Thread(target=race_key, args=(c2,))
    t1.start(); t2.start(); barrier2.wait(); t1.join(); t2.join()
    key_edges = dbq("SELECT frame_no FROM frame_parse WHERE frame_no=?", (f"FRM-KEY-{run}",))
    log(f"  同键对撞: 两路状态={sorted(res2)} 落边={len(key_edges)}条")
    if sorted(res2) != [200, 400] or len(key_edges) != 1:
        fails.append(f"同键对撞失败:状态{sorted(res2)} 边{len(key_edges)}条")
    if fails:
        for f_ in fails:
            log(f"  FAIL {f_}")
        return 1
    log("== 切流压测全绿:连续零失败、主键不撞、重载不吞单 ==")
    return 0


# ---------------------------------------------------------------- accept
def phase_accept(run: str) -> int:
    """五页账实核对:入库列表→帧解析详情→解压进度→归档队列→校验详情。"""
    c = Client("核对")
    fails: list[str] = []
    log("== 五页账实核对 ==")
    pages = [("samples", "入库列表"), ("frames", "帧解析详情"), ("inflate", "解压进度"),
             ("archives", "归档队列"), ("checksums", "校验详情")]
    page_formal: dict[str, int] = {}
    for slug, title in pages:
        st, items = c.get(f"/api/{slug}")
        st2, summary = c.get(f"/api/{slug}/summary")
        if st != 200 or st2 != 200:
            fails.append(f"{title}: 页面接口异常 HTTP {st}/{st2}")
            continue
        total_api = summary.get("total")
        log(f"  [{title}] 列表 {len(items.get('items', []))} 行, 汇总 total={total_api}")
        fc = summary.get("formal_frame_count")
        if fc is None:
            fc = summary.get("formal_count")
        if fc is not None:
            page_formal[title] = fc
        if slug == "frames":
            formal = summary.get("formal_count")
            db_formal = dbq("SELECT COUNT(*) c FROM frame_parse WHERE status='正式'")[0]["c"]
            log(f"    正帧计数: 页={formal} 库={db_formal}")
            if formal != db_formal:
                fails.append(f"帧解析详情账实不符: 页{formal} != 库{db_formal}")
            if summary.get("torn_formal_edges"):
                fails.append(f"帧解析详情撕裂边: {summary.get('torn_formal_edges')}")
        if slug == "inflate":
            shadow = summary.get("shadow_blocked") or {}
            decomp = summary.get("decompressible") or {}
            log(f"    可解压齐套={decomp.get('count')} 影子阻断={shadow.get('count')}")
            if shadow.get("count"):
                fails.append(f"解压进度残留挂靠影子 {shadow.get('jobs')}")
        if slug == "samples":
            bad = (summary.get("by_status") or {}).get("坏魔数", 0)
            rejects = summary.get("bad_head_rejects") or []
            log(f"    坏魔数={bad} 坏头拒因条数={len(rejects)} 正帧计数={summary.get('formal_frame_count')}")
            if bad and not rejects:
                fails.append("入库列表有坏魔数样本但缺坏头拒因")
    # 三面读数分叉即失败:入库列表/帧解析详情/解压进度须同读正帧集合
    if page_formal:
        vals = set(page_formal.values())
        log(f"    三面正帧读数={page_formal}")
        if len(vals) != 1:
            fails.append(f"三面正帧读数分叉: {page_formal}")
    torn = dbq(
        "SELECT f.frame_no, s.status FROM frame_parse f JOIN sample_inbound s ON s.sample_tag=f.sample_tag "
        "WHERE f.status='正式' AND s.status IN ('坏魔数','截断','越界','失败')"
    )
    if torn:
        fails.append(f"跨表联查撕裂: {torn}")
    st, snap = c.get("/api/gate/snapshot?ref=accept")
    if st != 200:
        fails.append("联读快照异常")
    if fails:
        for f_ in fails:
            log(f"  FAIL {f_}")
        return 1
    log("== 五页账实核对全绿 ==")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=["repro", "stress", "accept", "all"])
    ap.add_argument("--rounds", type=int, default=30)
    args = ap.parse_args()
    run = str(int(time.time()))[-7:]
    rc = 0
    if args.phase in ("repro", "all"):
        rc |= phase_repro(run)
    if args.phase in ("stress", "all"):
        rc |= phase_stress(run, args.rounds)
    if args.phase in ("accept", "all"):
        rc |= phase_accept(run)
    return rc


if __name__ == "__main__":
    sys.exit(main())
