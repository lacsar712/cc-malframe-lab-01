/* 畸形字节流台 · 压缩层解压 */
(function () {
  const api = "/api/inflate";
  const title = "压缩层解压";
  async function refresh() {
    const rows = await MF.get(api);
    MF.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "status", "job_no"]);
    const sum = await MF.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
    MF.renderStreamStrip(document.getElementById("stream-strip"), sum);
    renderReconcile(sum);
  }
  function renderReconcile(sum) {
    const box = document.getElementById("inflate-reconcile");
    if (!box || !sum) return;
    const dec = sum.decompressible || { count: 0, jobs: [] };
    const sh = sum.shadow_blocked || { count: 0, jobs: [] };
    let html = '<div class="chip ok">可解压齐套 ' + dec.count + "</div> ";
    html += '<div class="chip ' + (sh.count ? "warn" : "ok") + '">影子阻断 ' + sh.count + "</div>";
    if (dec.jobs && dec.jobs.length) {
      html += '<p class="muted">齐套灯(只认正帧集合):</p><ul>' +
        dec.jobs.slice(0, 8).map(j => "<li>" + (j.job_no || "") + " · 帧 " + (j.frame_no || "") + "</li>").join("") + "</ul>";
    }
    if (sh.jobs && sh.jobs.length) {
      html += '<p class="muted">影子入帧(不齐套,阻断):</p><ul>' +
        sh.jobs.slice(0, 8).map(j => "<li>" + (j.job_no || "") + " · 帧 " + (j.frame_no || "") + " · " + (j.reason || "") + "</li>").join("") + "</ul>";
    }
    box.innerHTML = html;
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
