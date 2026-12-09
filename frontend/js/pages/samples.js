/* 畸形字节流台 · 样本入库 */
(function () {
  const api = "/api/samples";
  const title = "样本入库";
  async function refresh() {
    const rows = await MF.get(api);
    const items = rows.items || [];
    // 入库列表徽标：同一键只亮一套灯（坏头拒因红 / 可推进绿），并附拒因。
    MF.renderTable(document.getElementById("data-table"), items, ["id", "status", "sample_tag", "gate"]);
    const sum = await MF.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
    const gv = await MF.get(api + "/gate");
    MF.renderGatePanel(document.getElementById("gate-box"), gv, { lamps: gv.lamps });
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
        MF.renderGatePanel(document.getElementById("gate-box"), out.gate,
          { lamps: (out.gate.checks || []).map((c) => ({ sample_tag: c.title, lamp: c.lamp, reason: c.reason, advanceable: c.advanceable })) });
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
