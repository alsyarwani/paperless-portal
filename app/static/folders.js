"use strict";
/* Halaman Folder ala Explorer: pohon di kiri, isi di kanan. Dimuat setelah app.js. */
const F = { map: [], byCode: {}, sel: "", scope: "folder", page: 1, groups: {}, items: [], picked: new Set(), last: null, q: "", req: 0,
            view: localStorage.getItem("fView") || "list", open: new Set(JSON.parse(localStorage.getItem("fOpen") || "[]")) };
const fParent = (c) => c.includes(".") ? c.slice(0, c.lastIndexOf(".")) : "";
const fUnder = (c, r) => c === r || c.startsWith(r + ".");
const fKids = (c) => F.map.filter((f) => fParent(f.code) === c);
const fKey = (i) => i.inst + ":" + i.id;
const fSaveOpen = () => { try { localStorage.setItem("fOpen", JSON.stringify([...F.open])); } catch {} };

async function fLoadMap() {
  const r = await api("/api/folders");
  F.map = r.folders; F.max = r.max_depth; F.byCode = Object.fromEntries(F.map.map((f) => [f.code, f]));
  if (F.scope === "folder" && F.sel && !F.byCode[F.sel]) F.sel = "";
  fTree();
}
const initFolders = guard(async () => {
  await fLoadMap();
  const docs = INST.filter((i) => i.enabled && i.kind === "paperless"), imm = INST.filter((i) => i.enabled && i.kind === "immich");
  const opt = (l, none) => l.map((i) => `<option value="${i.id}">${esc(i.name)}</option>`).join("") || `<option value="">${none}</option>`;
  $("#fDocTo").innerHTML = opt(docs, "(belum ada Paperless)");
  $("#fMediaTo").innerHTML = opt(imm, "(belum ada Immich)");
  for (const [id, k] of [["#fDocTo", "fDocTo"], ["#fMediaTo", "fMediaTo"]]) {
    const s = $(id), v = localStorage.getItem(k);
    if (v && [...s.options].some((o) => o.value === v)) s.value = v;
    s.onchange = () => { try { localStorage.setItem(k, s.value); } catch {} };
  }
  await fOpenFolder(F.sel, F.scope);
});

/* ------------------------------------------------------------------ pohon */
function fTree() {
  const row = (code, scope, icon, label, kids, open, extra = "") => `<div class="fnode ${F.scope === scope && F.sel === code ? "on" : ""}" data-code="${code}" data-scope="${scope}" ${scope === "folder" && code ? 'draggable="true"' : ""} style="padding-left:${code ? 6 + 16 * code.split(".").length : 6}px">
    <span class="tw" data-tw="${code}">${kids ? (open ? "▾" : "▸") : ""}</span><span>${icon}</span><span class="nm">${label}</span>${extra}</div>`;
  const walk = (p) => fKids(p).map((f) => {
    const kids = fKids(f.code).length, open = F.open.has(f.code);
    return row(f.code, "folder", open && kids ? "📂" : "📁", `<b class="fcode">${f.code.slice(-3)}</b> ${esc(f.name)}`, kids, open,
      f.moving_to ? `<span class="badge bad">pindah tertunda</span>` : "") + (open ? walk(f.code) : "");
  }).join("");
  $("#fTree").innerHTML = row("", "folder", "🗂", "Semua folder", 0, true) + walk("") +
    row("", "none", "📥", "Belum dikelompokkan", 0, true);
}
$("#fTree").addEventListener("click", guard(async (e) => {
  const tw = e.target.closest("[data-tw]"), n = e.target.closest(".fnode"); if (!n) return;
  if (tw && tw.textContent) { const c = tw.dataset.tw; F.open.has(c) ? F.open.delete(c) : F.open.add(c); fSaveOpen(); return fTree(); }
  await fOpenFolder(n.dataset.code, n.dataset.scope);
}));

/* ------------------------------------------------------------------ isi folder */
async function fOpenFolder(code, scope = "folder") {
  F.sel = code; F.scope = scope; F.q = ""; $("#fQ").value = "";
  for (let p = fParent(code); p; p = fParent(p)) F.open.add(p);
  if (code) F.open.add(code);
  fSaveOpen(); fTree(); fCrumb();
  await fReload();
}
function fCrumb() {
  const f = F.byCode[F.sel];
  const parts = F.sel ? F.sel.split(".").map((_, i, a) => a.slice(0, i + 1).join(".")) : [];
  $("#fCrumb").innerHTML = F.scope === "none" ? "📥 Belum dikelompokkan" :
    `<a href="#" data-crumb="">Semua folder</a>` + parts.map((c) => ` › <a href="#" data-crumb="${c}">${esc(F.byCode[c]?.name)}</a>`).join("") +
    (F.sel ? ` <code>${F.sel}</code>` : "");
  $("#fNote").textContent = f?.note || "";
  $("#fNote").classList.toggle("hidden", !f?.note);
  const isF = F.scope === "folder", real = isF && !!f;
  $("#fNew").disabled = !isF || (real && F.sel.split(".").length >= F.max);
  for (const id of ["#fRen", "#fMove", "#fDel"]) $(id).classList.toggle("hidden", !real);
  $("#fResume").classList.toggle("hidden", !f?.moving_to);
  $("#fUpBox").classList.toggle("hidden", !real);
  $("#fQ").placeholder = real ? `Cari di ${f.name} dan subfoldernya…` : F.scope === "none" ? "Cari di yang belum dikelompokkan…" : "Cari di semua dokumen, foto, dan video…";
}
$("#fCrumb").addEventListener("click", guard(async (e) => {
  const a = e.target.closest("[data-crumb]"); if (!a) return; e.preventDefault(); await fOpenFolder(a.dataset.crumb);
}));
async function fReload() {
  F.page = 1; F.groups = {}; F.items = []; F.picked.clear();
  if (F.scope === "folder" && !F.sel && !F.q) { F.req++; return fRender(); }
  await fFetch();
}
async function fFetch(only = "") {
  const my = ++F.req, scope = F.scope === "folder" && !F.sel ? "all" : F.scope;
  const rec = F.scope === "folder" && (F.q || $("#fRec").checked);
  $("#fStatus").textContent = "memuat…";
  let res;
  try { res = await api(`/api/folder-items?scope=${scope}&code=${F.sel}&recursive=${!!rec}&q=${encodeURIComponent(F.q)}&page=${F.page}&instances=${only}`); }
  catch (e) { if (my === F.req) $("#fStatus").textContent = ""; throw e; }
  if (my !== F.req) return;  // sudah pindah folder
  for (const g of res) {
    F.groups[g.id] = g;
    for (const it of g.results) if (!F.items.some((x) => fKey(x) === fKey(it))) F.items.push({ ...it, instName: g.name });
  }
  fRender();
}
function fRender() {
  const subs = F.scope === "folder" && !F.q ? fKids(F.sel) : [];
  const gs = Object.values(F.groups), wide = F.q || $("#fRec").checked;
  // hasil pencarian dibiarkan urut relevansi; isi folder diurutkan seperti Explorer
  const items = F.q ? F.items : [...F.items].sort((a, b) => a.title.localeCompare(b.title, "id", { numeric: true }));
  F.shown = items;
  $("#fErr").innerHTML = gs.filter((g) => g.error).map((g) => `<div class="err small">${esc(g.name)}: ${esc(g.error)}</div>`).join("");
  const icon = { dokumen: "📄", foto: "🖼", video: "🎞" };
  const rj = (i) => i.ref ? ` <span class="badge INFO" title="${i.missing ? "Dokumennya sudah dihapus atau hak bacanya dicabut" : i.home ? "Aslinya di " + esc(i.home_path) : "Hanya hak baca"}">${i.missing ? "rujukan putus" : "↪ rujukan"}</span>` : "";
  const buka = (i) => i.link ? `<a href="${esc(i.link)}" target="_blank" rel="noopener">Buka ↗</a>` : "";
  const th = (i) => i.missing ? "" : `<img loading="lazy" src="/api/item-thumb/${i.inst}/${i.id}" alt="">`;
  const where = (i) => wide || F.q ? `<div class="small muted">${i.code ? `<a href="#" data-crumb="${esc(i.code)}">${esc(i.path)}</a> <code>${esc(i.code)}</code>` : F.q && i.kind === "paperless" ? "belum dikelompokkan" : ""}</div>` : "";
  const on = (i) => F.picked.has(fKey(i)) ? "on" : "";
  if (F.view === "grid") {
    $("#fList").innerHTML = `<div class="fgrid">` +
      subs.map((f) => `<div class="fcell fsub" data-code="${f.code}" draggable="true"><div class="big">📁</div><div class="nm">${esc(f.name)}</div><div class="small muted">${f.code}</div></div>`).join("") +
      items.map((i) => `<div class="fcell fitem ${on(i)}" data-key="${fKey(i)}" draggable="true">${th(i)}<div class="nm">${icon[i.type]} ${esc(i.title)}${rj(i)}</div>${where(i)}</div>`).join("") + `</div>`;
  } else {
    $("#fList").innerHTML = subs.length || items.length ? `<table class="tbl"><thead><tr><th></th><th>Nama</th><th>Jenis</th><th>Tanggal</th><th>Tersimpan di</th><th></th></tr></thead><tbody>` +
      subs.map((f) => `<tr class="fsub click" data-code="${f.code}" draggable="true"><td>📁</td><td><b>${esc(f.name)}</b></td><td>folder</td><td></td><td><code>${f.code}</code></td><td></td></tr>`).join("") +
      items.map((i) => `<tr class="fitem ${on(i)}" data-key="${fKey(i)}" draggable="true"><td>${icon[i.type]}</td><td>${esc(i.title)}${rj(i)}${i.file && i.file !== i.title ? `<div class="small muted">${esc(i.file)}</div>` : ""}${where(i)}${i.highlights ? `<div class="small muted hl">${highlight(i.highlights)}</div>` : ""}</td>
        <td>${i.type}</td><td class="small">${esc(i.created)}</td><td class="small">${esc(i.instName)}</td><td>${buka(i)}</td></tr>`).join("") + `</tbody></table>` : "";
  }
  if (!subs.length && !items.length) $("#fList").innerHTML = `<div class="panel muted">${F.q ? "Tidak ada hasil." : F.scope === "folder" && !F.sel ? "Belum ada folder. Klik <b>Folder baru</b>." : "Kosong. Seret file ke sini untuk mengunggah."}</div>`;
  $("#fMore").classList.toggle("hidden", !gs.some((g) => g.has_more));
  fStatus();
}
function fStatus() {
  const n = F.picked.size, gs = Object.values(F.groups);
  const tot = gs.reduce((a, g) => a + (g.count || 0), 0);
  $("#fStatus").textContent = `${fmt(F.items.length)} file ditampilkan${gs.length ? ` · ${fmt(tot)} dokumen Paperless` : ""}` + (n ? ` · ${n} dipilih` : "");
  $("#fPick").classList.toggle("hidden", !n);
  $("#fOut").classList.toggle("hidden", F.scope === "none");
}
$("#fMore").onclick = guard(async () => {
  const ids = Object.values(F.groups).filter((g) => g.has_more).map((g) => g.id);
  F.page++; await fFetch(ids.join(","));
});
$("#fList").addEventListener("click", guard(async (e) => {
  if (e.target.closest("a[target]")) return;
  const a = e.target.closest("[data-crumb]"); if (a) { e.preventDefault(); return fOpenFolder(a.dataset.crumb); }
  const sub = e.target.closest(".fsub"); if (sub) return fOpenFolder(sub.dataset.code);
  const it = e.target.closest(".fitem"); if (!it) return;
  const k = it.dataset.key, keys = F.shown.map(fKey);
  if (e.shiftKey && F.last && keys.includes(F.last)) {
    const [x, y] = [keys.indexOf(F.last), keys.indexOf(k)].sort((p, q) => p - q);
    if (!(e.metaKey || e.ctrlKey)) F.picked.clear();
    keys.slice(x, y + 1).forEach((v) => F.picked.add(v));
  } else if (e.metaKey || e.ctrlKey) { F.picked.has(k) ? F.picked.delete(k) : F.picked.add(k); F.last = k; }
  else { F.picked.clear(); F.picked.add(k); F.last = k; }
  $$(".fitem", $("#fList")).forEach((el) => el.classList.toggle("on", F.picked.has(el.dataset.key)));
  fStatus();
}));
$("#fList").addEventListener("dblclick", (e) => {
  const it = e.target.closest(".fitem"); if (!it) return;
  const i = F.items.find((x) => fKey(x) === it.dataset.key); if (i?.link) window.open(i.link, "_blank", "noopener");
});
$("#fAll").onclick = () => { F.shown?.forEach((i) => F.picked.add(fKey(i))); fRender(); };
$("#fRec").onchange = guard(fReload);
$("#fView").onclick = () => { F.view = F.view === "list" ? "grid" : "list"; try { localStorage.setItem("fView", F.view); } catch {} fRender(); };
$("#fSearch").addEventListener("submit", guard(async (e) => { e.preventDefault(); F.q = $("#fQ").value.trim(); await fReload(); }));

/* ------------------------------------------------------------------ dialog pilih folder */
function fChoose(title, { exclude = null, root = false } = {}) {
  const d = $("#fDlg"), list = $("#fDlgList"), q = $("#fDlgQ");
  $("#fDlgTitle").textContent = title; q.value = "";
  const draw = () => {
    const s = q.value.trim().toLowerCase();
    list.innerHTML = (root && !s ? `<div class="fnode" data-pick="">🗂 Paling atas</div>` : "") +
      F.map.filter((f) => !(exclude && fUnder(f.code, exclude)) && (!s || (f.code + " " + f.name).toLowerCase().includes(s)))
        .map((f) => `<div class="fnode" data-pick="${f.code}" style="padding-left:${6 + (s ? 0 : 16 * (f.code.split(".").length - 1))}px">📁 <b class="fcode">${f.code}</b> ${esc(f.name)}</div>`).join("");
  };
  draw(); q.oninput = draw; d.showModal(); q.focus();
  return new Promise((ok) => {
    let res = null;
    list.onclick = (e) => { const n = e.target.closest("[data-pick]"); if (n) { res = n.dataset.pick; d.close(); } };
    $("#fDlgX").onclick = () => d.close();
    d.onclose = () => ok(res);
  });
}

/* ------------------------------------------------------------------ aksi folder */
$("#fNew").onclick = guard(async () => {
  const name = prompt(F.sel ? `Folder baru di dalam ${F.byCode[F.sel].name}:` : "Folder baru paling atas:"); if (!name?.trim()) return;
  const f = await api("/api/folders", { method: "POST", body: { parent: F.sel, name } });
  if (F.sel) F.open.add(F.sel);
  await fLoadMap(); fRender(); toast(`Folder ${f.code} dibuat.`);
});
$("#fRen").onclick = guard(async () => {
  const f = F.byCode[F.sel];
  const name = prompt("Nama folder (nomor tidak berubah):", f.name); if (name === null) return;
  const note = prompt("Catatan (boleh kosong):", f.note); if (note === null) return;
  await api(`/api/folders/${f.code}`, { method: "PUT", body: { name, note } });
  await fLoadMap(); fCrumb(); fRender();
});
async function fMoveFolder(code, parent) {
  if (parent === fParent(code)) return;
  if (!confirm(`Pindahkan folder "${F.byCode[code].name}" ke ${parent ? `"${F.byCode[parent].name}"` : "paling atas"}?\nNomornya berubah, dan nomor di semua file di dalamnya ikut ditulis ulang.`)) return;
  toast("Memindahkan…");
  try {
    const r = await api(`/api/folders/${code}/move`, { method: "POST", body: { parent } });
    toast(`Selesai: nomor baru ${r.code}, ${fmt(r.files)} file diperbarui.`);
    if (fUnder(F.sel, code)) F.sel = r.code + F.sel.slice(code.length);
  } finally { await fLoadMap(); await fOpenFolder(F.sel, F.scope); }
}
$("#fMove").onclick = guard(async () => {
  const p = await fChoose("Pindahkan folder ke…", { exclude: F.sel, root: true }); if (p !== null) await fMoveFolder(F.sel, p);
});
$("#fResume").onclick = guard(async () => {
  const r = await api(`/api/folders/${F.sel}/resume`, { method: "POST" });
  toast(`Pemindahan selesai: ${r.code}.`); F.sel = r.code; await fLoadMap(); await fOpenFolder(F.sel);
});
$("#fDel").onclick = guard(async () => {
  const f = F.byCode[F.sel];
  if (!confirm(`Hapus folder "${f.name}" (${f.code})? Hanya bisa kalau kosong.`)) return;
  await api(`/api/folders/${f.code}`, { method: "DELETE" });
  F.sel = fParent(f.code); await fLoadMap(); await fOpenFolder(F.sel); toast("Folder dihapus.");
});

/* ------------------------------------------------------------------ pindah file */
async function fAssign(code, keys) {
  const items = keys.map((k) => { const [inst, ...id] = k.split(":"); return { inst: +inst, id: id.join(":"), ref: F.items.find((x) => fKey(x) === k)?.ref || null }; });
  const r = await api("/api/folder-assign", { method: "POST", body: { code, items } });
  toast(r.errors.length ? r.errors.join("; ") : `${fmt(r.done)} file ${code ? `dipindah ke ${code}` : "dikeluarkan dari folder"}.`, !!r.errors.length);
  await fReload();
}
$("#fPickMove").onclick = guard(async () => { const c = await fChoose("Pindahkan file ke…"); if (c) await fAssign(c, [...F.picked]); });
$("#fOut").onclick = guard(async () => {
  if (confirm(`Keluarkan ${F.picked.size} file dari foldernya? File tetap ada di Paperless/Immich.`)) await fAssign(null, [...F.picked]);
});

/* ------------------------------------------------------------------ seret & lepas */
let fDrag = null;
$("#page-folders").addEventListener("dragstart", (e) => {
  const it = e.target.closest(".fitem"), fo = e.target.closest(".fsub, .fnode[draggable]");
  if (it) { const k = it.dataset.key; fDrag = { items: F.picked.has(k) ? [...F.picked] : [k] }; }
  else if (fo) fDrag = { folder: fo.dataset.code };
  else return;
  e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", "portal");
});
$("#page-folders").addEventListener("dragend", () => { fDrag = null; $$(".drop").forEach((x) => x.classList.remove("drop")); });
const fDropAt = (e) => {
  const n = e.target.closest(".fnode[data-scope=folder], .fsub");
  if (n) return { el: n, code: n.dataset.code };
  return !fDrag && e.target.closest("#fMain") && F.scope === "folder" && F.sel ? { el: $("#fMain"), code: F.sel } : null;
};
$("#page-folders").addEventListener("dragover", (e) => {
  e.preventDefault();
  $$(".drop").forEach((x) => x.classList.remove("drop"));
  const t = fDropAt(e);
  if (t && (t.code || fDrag?.folder)) t.el.classList.add("drop"); else e.dataTransfer.dropEffect = "none";
});
$("#page-folders").addEventListener("drop", guard(async (e) => {
  e.preventDefault(); $$(".drop").forEach((x) => x.classList.remove("drop"));
  const t = fDropAt(e), d = fDrag; fDrag = null; if (!t) return;
  if (d?.folder) { if (!fUnder(t.code, d.folder)) await fMoveFolder(d.folder, t.code); }
  else if (d?.items) { if (t.code) await fAssign(t.code, d.items); }
  else if (t.code && e.dataTransfer.files.length) await fUpload(t.code, [...e.dataTransfer.files]);
}));

/* ------------------------------------------------------------------ unggah */
const F_MEDIA = /\.(jpe?g|png|gif|webp|heic|heif|avif|bmp|tiff?|dng|cr2|cr3|nef|arw|mp4|mov|mkv|avi|3gp|m4v|mts|m2ts|webm)$/i;
$("#fUpBtn").onclick = () => $("#fUpFile").click();
$("#fUpFile").onchange = guard(async (e) => { const l = [...e.target.files]; e.target.value = ""; await fUpload(F.sel, l); });
async function fUpload(code, files) {
  const box = $("#fUpLog"); box.classList.remove("hidden");
  const wait = [];
  for (const f of files) {
    const media = !$("#fForceDoc").checked && (F_MEDIA.test(f.name) || /^(image|video)\//.test(f.type));
    const inst = $(media ? "#fMediaTo" : "#fDocTo").value;
    const line = document.createElement("div"); line.className = "small"; box.prepend(line);
    const say = (s, cls = "") => { line.innerHTML = `<span class="badge ${cls}">${esc(s.status)}</span> ${esc(f.name)} → <code>${code}</code> ${esc(s.message || "")}`; };
    if (!inst) { say({ status: "gagal", message: `belum ada instance ${media ? "Immich" : "Paperless"} aktif` }, "bad"); continue; }
    say({ status: "mengunggah" }, "antri");
    try {
      const r = await api(`/api/folders/${code}/upload?inst=${inst}&filename=${encodeURIComponent(f.name)}&mtime=${f.lastModified / 1000}`, { method: "PUT", body: undefined, raw: f });
      say(r, r.status === "ok" ? "ok" : "antri");
      if (r.task) wait.push({ inst, task: r.task, say });
    } catch (err) { say({ status: "gagal", message: err.message }, "bad"); if (err.message === "belum login") return; }
  }
  if (F.sel === code) await fReload();
  for (let n = 0; wait.length && n < 200; n++) {
    await new Promise((r) => setTimeout(r, 3000));
    let hit = false;
    for (const w of [...wait]) {
      try {
        const s = await api(`/api/folder-task?inst=${w.inst}&task=${encodeURIComponent(w.task)}`);
        if (s.status === "proses") continue;
        w.say(s, s.status === "ok" ? "ok" : s.status === "duplikat" ? "antri" : "bad"); wait.splice(wait.indexOf(w), 1); hit = true;
      } catch { /* coba lagi putaran berikutnya */ }
    }
    if (hit && F.sel === code && !F.q && !F.picked.size) await fReload().catch(() => {});
  }
  for (const w of wait) w.say({ status: "proses", message: "masih diproses Paperless; cek menu Task gagal nanti" }, "antri");
}

/* ------------------------------------------------------------------ rekap duplikat */
const R = { tab: "ganda", rows: [] };
const initRekap = guard(async () => { await (R.tab === "ganda" ? gLoad() : rLoad()); });
$("#rTabs").addEventListener("click", (e) => {
  const c = e.target.closest("[data-rt]"); if (!c) return;
  R.tab = c.dataset.rt;
  $$(".chip", $("#rTabs")).forEach((x) => x.classList.toggle("on", x === c));
  $("#rGanda").classList.toggle("hidden", R.tab !== "ganda"); $("#rTahan").classList.toggle("hidden", R.tab === "ganda");
  initRekap();
});
async function gLoad() {
  $("#gInfo").textContent = "memuat…";
  let r; try { r = await api("/api/rekap/ganda"); } catch (e) { $("#gInfo").textContent = ""; throw e; }
  R.rows = r.rows; R.err = r.errors; gDraw();
}
function gShown() {
  const k = $("#gShow").value, q = $("#gQ").value.trim().toLowerCase();
  return R.rows.filter((x) => (k === "" || x.kept === (k === "1")) && (!q || (x.title + " " + x.places.map((p) => p.code + " " + p.path).join(" ")).toLowerCase().includes(q)));
}
function gDraw() {
  const l = gShown(), n = R.rows.filter((x) => !x.kept).length;
  $("#gInfo").innerHTML = `${fmt(n)} perlu diputuskan · ${fmt(R.rows.length - n)} dibiarkan` + R.err.map((e) => `<div class="err">${esc(e)}</div>`).join("");
  $("#gAll").disabled = !l.some((x) => !x.kept);
  $("#gList").innerHTML = l.length ? `<table class="tbl"><thead><tr><th>File</th><th>Ada di folder</th><th></th></tr></thead><tbody>` + l.slice(0, 500).map((x) => {
    const i = R.rows.indexOf(x);
    return `<tr><td>${x.link ? `<a href="${esc(x.link)}" target="_blank" rel="noopener">${esc(x.title)} ↗</a>` : esc(x.title)}<div class="small muted">${esc(x.inst_name)}${x.missing ? " · rujukan putus" : ""}</div></td>
      <td>${x.places.map((p) => `<div class="row gap" style="margin-bottom:4px"><button class="btn small" data-glepas="${i}" data-code="${esc(p.code)}">Lepas</button><span><code>${esc(p.code)}</code> ${esc(p.path)}${p.home ? ` <span class="badge">nomor utama</span>` : ""}</span></div>`).join("")}</td>
      <td><button class="btn small" data-gkeep="${i}">${x.kept ? "Batal biarkan" : "Biarkan"}</button></td></tr>`;
  }).join("") + `</tbody></table>${l.length > 500 ? `<p class="small muted">… dan ${fmt(l.length - 500)} lagi; saring untuk melihatnya</p>` : ""}` : `<div class="panel muted">Tidak ada.</div>`;
}
$("#gShow").onchange = gDraw; $("#gQ").oninput = gDraw;
const gKeep = (rows, keep) => api("/api/rekap/ganda/keputusan", { method: "POST", body: { keep, items: rows.map((x) => ({ inst: x.inst, id: x.id, codes: x.places.map((p) => p.code) })) } });
$("#gAll").onclick = guard(async () => {
  const l = gShown().filter((x) => !x.kept);
  if (!confirm(`Biarkan ${fmt(l.length)} file tetap di semua foldernya?`)) return;
  await gKeep(l, true); await gLoad();
});
$("#gList").addEventListener("click", guard(async (e) => {
  const k = e.target.closest("[data-gkeep]"), b = e.target.closest("[data-glepas]");
  if (k) { const x = R.rows[+k.dataset.gkeep]; await gKeep([x], !x.kept); return gLoad(); }
  if (!b) return;
  const x = R.rows[+b.dataset.glepas], code = b.dataset.code;
  if (!confirm(`Lepas "${x.title}" dari folder ${code}? Filenya tidak dihapus dan tetap ada di folder lainnya.`)) return;
  await api("/api/rekap/ganda/lepas", { method: "POST", body: { inst: x.inst, id: x.id, code } }); await gLoad();
}));
const rLoad = guard(async () => {
  const r = await api("/api/rekap");
  $("#rInfo").textContent = `${fmt(r.rows.length)} file tertahan` + (r.pending ? ` · ${fmt(r.pending)} kiriman belum diketahui hasilnya (klik Periksa ulang)` : "");
  $("#rList").innerHTML = r.rows.length ? `<table class="tbl"><thead><tr><th>Folder</th><th>File</th><th>Kembar dengan</th><th>Dicatat</th><th></th></tr></thead><tbody>` +
    r.rows.map((x) => `<tr><td><code>${esc(x.code)}</code><div class="small muted">${esc(x.path)}</div></td><td>${esc(x.name)}</td>
      <td>${x.link ? `<a href="${esc(x.link)}" target="_blank" rel="noopener">#${esc(x.dup)} ↗</a>` : "?"} <span class="small muted">${esc(x.inst_name)}</span>${x.trash ? ` <span class="badge bad">di sampah</span>` : ""}</td>
      <td class="small">${esc(x.created.replace("T", " "))}${x.checked ? `<div class="muted">diperiksa ${esc(x.checked.replace("T", " "))}</div>` : ""}</td>
      <td><button class="btn small" data-rdel="${x.id}">Hapus catatan</button></td></tr>`).join("") + `</tbody></table>`
    : `<div class="panel muted">Tidak ada. Semua duplikat bisa dirujuk.</div>`;
});
$("#rList").addEventListener("click", guard(async (e) => {
  const b = e.target.closest("[data-rdel]"); if (!b || !confirm("Hapus catatan ini dari rekap? Dokumen di Paperless tidak berubah.")) return;
  await api("/api/rekap/hapus", { method: "POST", body: { ids: [+b.dataset.rdel] } }); await rLoad();
}));
$("#rCheck").onclick = guard(async () => {
  const b = $("#rCheck"); b.disabled = true; b.textContent = "Memeriksa…";
  try {
    const r = await api("/api/rekap/periksa", { method: "POST" });
    toast(`${fmt(r.resolved)} sekarang dirujuk di foldernya, ${fmt(r.left)} masih tertahan.` + (r.errors.length ? " Galat: " + r.errors.join("; ") : ""), !!r.errors.length);
  } finally { b.disabled = false; b.textContent = "Periksa ulang"; await initRekap(); }
});
