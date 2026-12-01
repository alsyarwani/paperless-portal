"use strict";
/* Halaman Impor folder: pilih folder di mount server, pratinjau, lalu jalankan sebagai job. */
const I = { path: "", target: "", plan: null, free: 0 };
const iSize = (b) => b >= 1e9 ? (b / 1e9).toFixed(1).replace(".", ",") + " GB" : b >= 1e6 ? Math.round(b / 1e6) + " MB" : Math.ceil(b / 1e3) + " KB";
const iOpt = () => ({ path: I.path, target: I.target, with_self: $("#iSelf").checked, numbers: $("#iNum").checked, photos_to_docs: $("#iScan").checked });
function iStale() { I.plan = null; $("#iPlan").classList.add("hidden"); }

const initImpor = guard(async () => {
  F.map = (await api("/api/folders")).folders; F.byCode = Object.fromEntries(F.map.map((f) => [f.code, f]));
  if (I.target && !F.byCode[I.target]) I.target = "";
  const opt = (k, none) => INST.filter((i) => i.enabled && i.kind === k).map((i) => `<option value="${i.id}">${esc(i.name)}</option>`).join("") || `<option value="">${none}</option>`;
  $("#iDoc").innerHTML = opt("paperless", "(belum ada Paperless)"); $("#iMedia").innerHTML = opt("immich", "(belum ada Immich)");
  iTarget(); iStale();
  try { await iOpen(I.path); } catch (e) { if (!I.path) throw e; await iOpen(""); }
});
function iTarget() { $("#iTarget").textContent = I.target ? `${I.target} ${F.byCode[I.target].name}` : "Paling atas"; }
async function iOpen(path) {
  const r = await api(`/api/impor?path=${encodeURIComponent(path)}`);
  $("#iOff").classList.toggle("hidden", r.aktif); $("#iOn").classList.toggle("hidden", !r.aktif);
  if (!r.aktif) { $("#iOff").innerHTML = `Folder <code>${esc(r.root)}</code> belum dipasang di server. Tambahkan mount di compose portal, misalnya <code>/disk2/portal-uji/impor:${esc(r.root)}:ro</code>.`; return; }
  I.path = r.path; I.free = r.free;
  const parts = r.path ? r.path.split("/") : [];
  $("#iCrumb").innerHTML = `<a href="#" data-ip="">${esc(r.root)}</a>` + parts.map((p, n) => ` › <a href="#" data-ip="${esc(parts.slice(0, n + 1).join("/"))}">${esc(p)}</a>`).join("") +
    ` <span class="muted small">${fmt(r.dirs.length)} subfolder, ${fmt(r.files)} file langsung di sini</span>`;
  $("#iDirs").innerHTML = r.dirs.map((d) => `<div class="fnode" data-ip="${esc((r.path ? r.path + "/" : "") + d)}">📁 <span class="nm">${esc(d)}</span></div>`).join("") ||
    (r.files ? "" : `<p class="muted small">Kosong. Salin folder ke sini dulu di server.</p>`);
  $("#iSelfL").classList.toggle("hidden", !r.path);
  $("#iSelfL span").textContent = r.path ? `Buat juga folder "${parts.at(-1)}" (kalau tidak, hanya isinya yang masuk)` : "";
  iStale();
}
$("#page-impor").addEventListener("click", guard(async (e) => {
  const a = e.target.closest("[data-ip]"); if (a) { e.preventDefault(); await iOpen(a.dataset.ip); }
}));
$("#iReload").onclick = initImpor;
$("#iTarget").onclick = guard(async () => {
  const c = await fChoose("Masuk ke folder…", { root: true }); if (c !== null) { I.target = c; iTarget(); iStale(); }
});
for (const id of ["#iSelf", "#iNum", "#iScan"]) $(id).onchange = iStale;

$("#iPrev").onclick = guard(async () => {
  const b = $("#iPrev"); b.disabled = true; b.textContent = "Memeriksa…"; iStale();
  try {
    const p = await api("/api/impor/preview", { method: "POST", body: iOpt() }), t = p.total; I.plan = p;
    const ext = Object.entries(p.skipped_ext).sort((x, y) => y[1] - x[1]).map(([k, n]) => `${esc(k)} (${fmt(n)})`).join(", ");
    const ada = t.dok + t.media + p.n_new > 0;
    $("#iPlan").innerHTML = `<h2>3. Pratinjau</h2>
      <div class="counts"><span><b>${fmt(p.n_new)}</b> folder baru</span><span><b>${fmt(p.n_folders - p.n_new)}</b> folder sudah ada</span><span><b>${fmt(t.dok)}</b> dokumen</span><span><b>${fmt(t.media)}</b> foto/video</span><span><b>${fmt(t.lewat)}</b> dilewati</span><span><b>${iSize(t.bytes)}</b> total</span><span><b>${iSize(p.free)}</b> sisa disk sumber</span></div>
      ${t.bytes > p.free * 0.9 ? `<p class="err">Ukuran impor hampir atau melebihi sisa disk. Impor bertahap per folder.</p>` : ""}
      ${ext ? `<p class="small">Jenis tidak didukung: ${ext}</p>` : ""}${t.kosong ? `<p class="small">${fmt(t.kosong)} file kosong (0 byte).</p>` : ""}
      ${p.n_notes ? `<details open><summary><b>${fmt(p.n_notes)} catatan</b></summary><div class="log ilog">${p.notes.map(esc).join("\n")}${p.n_notes > p.notes.length ? "\n…" : ""}</div></details>` : ""}
      <div class="itbl"><table class="tbl"><thead><tr><th>Nomor</th><th>Nama</th><th>Asal</th><th></th><th class="num">Dok</th><th class="num">Media</th><th class="num">Lewat</th></tr></thead><tbody>
      ${p.folders.map((f) => `<tr><td><code>${f.code}</code></td><td style="padding-left:${10 + 14 * (f.code.split(".").length - 1)}px">${esc(f.name)}</td><td class="small muted">${esc(f.src)}</td><td>${f.new ? `<span class="badge ok">baru</span>` : `<span class="badge">ada</span>`}</td><td class="num">${fmt(f.dok)}</td><td class="num">${fmt(f.media)}</td><td class="num">${fmt(f.lewat)}</td></tr>`).join("")}
      </tbody></table>${p.n_folders > p.folders.length ? `<p class="small muted">… dan ${fmt(p.n_folders - p.folders.length)} folder lain</p>` : ""}</div>
      <p class="muted small">File sumber tidak diubah atau dihapus. File yang isinya sudah ada tidak disalin: folder merujuk ke dokumen yang ada. Kalau dokumen itu tidak terbaca program, file masuk Rekap duplikat. Impor berjalan di server walau halaman ditutup.</p>
      <button class="btn primary" id="iGo" ${ada ? "" : "disabled"}>Impor sekarang</button>`;
    $("#iPlan").classList.remove("hidden"); $("#iPlan").scrollIntoView({ behavior: "smooth" });
    $("#iGo").onclick = guard(async () => {
      $("#iGo").disabled = true;
      try {
        const { id } = await api("/api/impor", { method: "POST", body: { ...iOpt(), digest: p.digest, doc_inst: +$("#iDoc").value || null, media_inst: +$("#iMedia").value || null } });
        iStale(); go("job-" + id);
      } catch (e) { if ($("#iGo")) $("#iGo").disabled = false; throw e; }
    });
  } finally { b.disabled = false; b.textContent = "Pratinjau"; }
});
