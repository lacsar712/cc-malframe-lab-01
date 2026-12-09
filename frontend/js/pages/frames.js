/* 畸形字节流台 · 魔数与帧解析 */
(function () {
  const api = "/api/frames";
  const title = "魔数与帧解析";
  async function refresh() {
    const rows = await MF.get(api);
    MF.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "status", "frame_no", "sample_tag"]);
    const sum = await MF.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
    const gv = await MF.get(api + "/gate");
    // 帧详情面：坏头拒因与正帧计数分区，影子帧显红带拒因。
    MF.renderGatePanel(document.getElementById("gate-box"), gv, { lamps: gv.lamps });
    const shadow = document.getElementById("shadow-box");
    if (shadow) {
      shadow.innerHTML = (gv.shadow_frames || []).map((s) =>
        '<div><span class="chip warn">坏头拒因</span> ' + MF.esc(s.frame_no) +
        ' → ' + MF.esc(s.sample_tag) + ' <span class="reject-reason">' + MF.esc(s.reason) + "</span></div>"
      ).join("") || '<span class="chip ok">无影子入帧</span>';
    }
    await refreshCutover();
  }
  async function refreshCutover() {
    const box = document.getElementById("cutover-box");
    if (!box) return;
    const b = await MF.get("/api/gate/cutover");
    const runs = b.runs || [];
    const allOk = !!b.metrics && b.metrics.all_zero_fail;
    box.innerHTML =
      '<div class="gate-counts"><span class="chip ' + (allOk ? "ok" : "warn") + '">切流指示：' +
      (allOk ? "连续零失败" : (runs.length ? "存在失败轮" : "尚未切流")) + "</span>" +
      '<span class="chip">轮次 ' + runs.length + "</span></div>" +
      runs.slice(0, 6).map((r) =>
        '<div class="cutover-row ' + (r.zero_fail ? "ok-row" : "warn-row") + '">' +
        MF.esc(r.run_tag) + " · 尝试" + r.attempts + " 放行" + r.admitted + " 冲突" + r.conflicts +
        " 帧行1 · " + (r.zero_fail ? '<span class="chip ok">零失败</span>' : '<span class="chip warn">失败</span>') +
        ' <span class="muted">' + MF.esc(r.note || "") + "</span></div>"
      ).join("");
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

    const bp = document.getElementById("btn-probe");
    if (bp) bp.onclick = async () => {
      try {
        const hex = document.getElementById("probe-hex").value.trim();
        const out = await MF.post("/api/codec/parse_frame", { hex });
        document.getElementById("probe-out").textContent = JSON.stringify(out, null, 2);
      } catch (ex) { MF.flash(ex, true); }
    };
    const bc = document.getElementById("btn-cutover");
    if (bc) bc.onclick = async () => {
      try {
        const workers = parseInt(document.getElementById("cutover-workers").value || "8", 10);
        const out = await MF.post("/api/gate/cutover", { workers });
        document.getElementById("cutover-out").textContent = JSON.stringify(out, null, 2);
        MF.flash(out.passed ? "切流轮通过：零失败/主键不撞/不吞单" : "切流轮未过", !out.passed);
        await refresh();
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
