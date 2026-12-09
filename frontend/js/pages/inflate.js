/* 畸形字节流台 · 压缩层解压 */
(function () {
  const api = "/api/inflate";
  const title = "压缩层解压";
  async function refresh() {
    const rows = await MF.get(api);
    const items = rows.items || [];
    // 解压进度策略灯：幽灵帧/影子入帧一律红，绝不可解压假绿。
    MF.renderTable(document.getElementById("data-table"), items, ["id", "status", "job_no", "gate"]);
    const sum = await MF.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
    const gv = await MF.get(api + "/gate");
    MF.renderGatePanel(document.getElementById("gate-box"), gv, { lamps: gv.job_lamps });
    const ghost = document.getElementById("ghost-box");
    if (ghost) {
      ghost.innerHTML = (gv.ghost_jobs || []).map((g) =>
        '<div><span class="chip warn">坏头拒因 · 假绿拦截</span> ' + MF.esc(g.job_no) +
        ' → ' + MF.esc(g.frame_no) + ' <span class="reject-reason">' + MF.esc(g.reason) + "</span></div>"
      ).join("") || '<span class="chip ok">无幽灵解压单</span>';
    }
  }
  function bind() {
    MF.wireChrome();
    document.getElementById("btn-refresh").onclick = () => refresh().catch((e) => MF.flash(e, true));
    document.getElementById("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        await MF.post(api, body);
        MF.flash(title + "已写入", false);
        e.target.reset();
        await refresh();
      } catch (ex) { MF.flash(ex, true); }
    };
    document.getElementById("btn-cross").onclick = async () => {
      try {
        const ref = document.getElementById("cross-ref").value.trim();
        const out = await MF.get("/api/gate/snapshot?ref=" + encodeURIComponent(ref));
        document.getElementById("cross-out").textContent = JSON.stringify(out, null, 2);
        MF.renderReadiness(document.getElementById("readiness-box"), out.readiness);
        MF.renderGatePanel(document.getElementById("gate-box"), out.reconcile,
          { lamps: (out.reconcile && out.reconcile.job_lamps) || [] });
      } catch (ex) { MF.flash(ex, true); }
    };

    const bp = document.getElementById("btn-probe");
    if (bp) bp.onclick = async () => {
      try {
        const hex = document.getElementById("probe-hex").value.trim();
        const out = await MF.post("/api/codec/inflate", { hex });
        document.getElementById("probe-out").textContent = JSON.stringify(out, null, 2);
      } catch (ex) { MF.flash(ex, true); }
    };
  }
  function start() {
    bind();
    setTimeout(async () => {
      try { await MF.boot(title); await refresh(); }
      catch (e) { MF.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
