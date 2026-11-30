"use strict";
/* Halaman Pipeline: profil isian + unggah banyak dokumen sekaligus. */
const P = { list: [], cur: null, meta: null, metaInst: 0, d: null, files: [], busy: false, dirty: false };
const pKosong = (inst) => ({ inst, title: "", created: "auto", correspondent: null, document_type: null, storage_path: null, tags: [], custom_fields: {}, asn: false,
  folder: "", owner: "token", view_users: [], view_groups: [], change_users: [], change_groups: [], duplicate: "skip" });
const pPx = () => INST.filter((i) => i.enabled && i.kind === "paperless");

const initPipeline = guard(async () => {
  if (P.busy) return;
  F.map = (await api("/api/folders")).folders; F.byCode = Object.fromEntries(F.map.map((f) => [f.code, f]));
  P.list = await api("/api/profiles");
  if (!pPx().length) { $("#pForm").classList.add("hidden"); $("#pEmpty").classList.remove("hidden"); return; }
  $("#pForm").classList.remove("hidden"); $("#pEmpty").classList.add("hidden");
  $("#pInst").innerHTML = pPx().map((i) => `<option value="${i.id}">${esc(i.name)}</option>`).join("");
  if (P.d && P.dirty) { pList(); return; }
  const last = +localStorage.getItem("pLast");
  await pOpen(P.list.find((p) => p.id === (P.cur?.id ?? last)) || P.list[0] || null);
});
function pList() {
  $("#pList").innerHTML = P.list.map((p) => `<span class="chip ${P.cur?.id === p.id ? "on" : ""}" data-pid="${p.id}">${esc(p.name)}</span>`).join("") +
    `<span class="chip ${P.cur ? "" : "on"}" data-pid="0">+ Profil baru</span>`;
  $("#pTitle").textContent = P.cur ? `Profil: ${P.cur.name}` + (P.dirty ? " (diubah, belum disimpan)" : "") : "Profil baru";
  $("#pSave").classList.toggle("hidden", !P.cur); $("#pDel").classList.toggle("hidden", !P.cur);
  $("#pGo").textContent = P.files.length ? `Unggah ${fmt(P.files.length)} dokumen` : "Unggah";
  $("#pGo").disabled = !P.files.length || P.busy;
}
async function pOpen(p) {
  P.cur = p; P.dirty = false;
  P.d = p ? { ...pKosong(p.data.inst), ...structuredClone(p.data) } : pKosong(+$("#pInst").value);
  try { localStorage.setItem("pLast", p?.id ?? 0); } catch {}
  if (![...$("#pInst").options].some((o) => +o.value === P.d.inst)) { toast("Paperless di profil ini sudah tidak aktif; pilih yang lain.", true); P.d.inst = +$("#pInst").value; }
  $("#pInst").value = P.d.inst;
  await pMeta();
}
async function pMeta(force) {
  pList();
  if (force || P.metaInst !== P.d.inst) {
    $("#pFields").innerHTML = `<p class="muted">Memuat daftar dari Paperless…</p>`;
    const inst = P.d.inst;
    try { const m = await api(`/api/pipeline/meta/${inst}`); if (inst !== P.d.inst) return; P.meta = m; P.metaInst = inst; }
    catch (e) { P.metaInst = 0; $("#pFields").innerHTML = `<p class="err">${esc(e.message)}</p>`; return; }
  }
  pDraw();
}
const pDirty = () => { P.dirty = true; pList(); };

/* ------------------------------------------------------------------ pemilih (chip + cari) */
function pPick(el, { options, value, multi, create, onChange }) {
  let sel = multi ? [...value] : value ? [value] : [];
  const name = (id) => options.find((o) => o.id === id)?.name;
  el.classList.add("ppick");
  el.innerHTML = `<span class="pchips"></span><input placeholder="cari…" autocomplete="off"><div class="pdrop hidden"></div>`;
  const inp = $("input", el), drop = $(".pdrop", el);
  const chips = () => { $(".pchips", el).innerHTML = sel.map((id) => `<span class="chip on ${name(id) ? "" : "lost"}" data-x="${id}" title="klik untuk melepas">${esc(name(id) ?? `#${id} (tidak ada)`)} ✕</span>`).join(""); };
  const put = () => { chips(); onChange(multi ? [...sel] : sel[0] ?? null); };
  const show = () => {
    const q = inp.value.trim().toLowerCase(), m = options.filter((o) => !sel.includes(o.id) && o.name.toLowerCase().includes(q)).slice(0, 60);
    drop.innerHTML = m.map((o) => `<div data-id="${o.id}">${esc(o.name)}</div>`).join("") +
      (create && q && !options.some((o) => o.name.toLowerCase() === q) ? `<div data-new="1">+ buat baru: <b>${esc(inp.value.trim())}</b></div>` : "") || `<div class="muted">tidak ada</div>`;
    drop.classList.remove("hidden");
  };
  const add = (id) => { sel = multi ? [...sel, id] : [id]; inp.value = ""; put(); multi ? show() : drop.classList.add("hidden"); };
  inp.onfocus = inp.oninput = show;
  inp.onblur = () => setTimeout(() => drop.classList.add("hidden"), 150);
  inp.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); $("[data-id],[data-new]", drop)?.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true })); } };
  drop.onmousedown = guard(async (e) => {
    e.preventDefault();
    const o = e.target.closest("[data-id],[data-new]"); if (!o) return;
    if (o.dataset.id) return add(+o.dataset.id);
    const x = await create(inp.value.trim()); if (!x) return;
    options.push(x); add(x.id);
  });
  $(".pchips", el).onclick = (e) => { const c = e.target.closest("[data-x]"); if (c) { sel = sel.filter((i) => i !== +c.dataset.x); put(); } };
  chips();
}
const pBuat = (kind, label) => async (name) => {
  const path = kind === "storage_paths" ? prompt(`Pola path untuk storage "${name}", misalnya {{ created_year }}/{{ correspondent }}/{{ title }}:`) : "";
  if (kind === "storage_paths" ? !path?.trim() : !confirm(`Buat ${label} baru "${name}" di Paperless?`)) return null;
  return api(`/api/pipeline/meta/${P.d.inst}`, { method: "POST", body: { kind, name, path } });
};

/* ------------------------------------------------------------------ formulir */
function pDraw() {
  const d = P.d, m = P.meta, izin = m.users.length || m.groups.length;
  const wf = m.workflows.map((w) => `<option value="${w.id}">${esc(w.name)}${w.enabled ? " (sedang aktif)" : ""}</option>`).join("");
  $("#pFields").innerHTML = `
    ${wf ? `<div class="row gap mb small">Isi dari workflow Paperless: <select id="pWf"><option value="">— pilih —</option>${wf}</select></div>` : ""}
    <div class="grid2">
      <div class="plab">Koresponden <div id="pCor"></div></div>
      <div class="plab">Jenis dokumen <div id="pTyp"></div></div>
      <div class="plab">Tag <div id="pTag"></div></div>
      <div class="plab">Storage path <div id="pSto"></div></div>
      <label>Judul <input id="pTit" placeholder="kosong = nama file" value="${esc(d.title)}"><span class="muted small">Variabel: {nama} {urut} {tanggal}</span></label>
      <label>Tanggal dokumen <span class="row gap"><select id="pCre"><option value="auto">ditebak Paperless dari isi</option><option value="file">tanggal file</option><option value="date">tanggal tertentu</option></select><input type="date" id="pDate"></span></label>
      <div class="plab">Nomor Folder <div class="row gap"><button type="button" class="btn small" id="pFol"></button><button type="button" class="btn small" id="pFolX">Kosongkan</button></div></div>
      <label>Kalau file sudah ada di Paperless <select id="pDup"><option value="skip">lewati, jangan diubah</option><option value="apply">terapkan isian ini ke dokumen yang ada</option></select></label>
    </div>
    <label class="check"><input type="checkbox" id="pAsn" ${d.asn ? "checked" : ""}> Beri ASN otomatis berurutan</label>
    <details ${Object.keys(d.custom_fields).length ? "open" : ""}><summary>Custom field (${m.custom_fields.length})</summary><div id="pCf" class="grid2"></div></details>
    <details ${d.owner !== "token" || d.view_users.length + d.view_groups.length + d.change_users.length + d.change_groups.length ? "open" : ""}><summary>Pemilik dan izin</summary>
      <div class="grid2"><label>Pemilik <select id="pOwn"><option value="token">pemilik token portal</option><option value="none">tanpa pemilik (semua bisa lihat)</option>${m.users.map((u) => `<option value="${u.id}">${esc(u.name)}</option>`).join("")}</select></label><span></span>
      ${izin ? `<div class="plab">User boleh melihat <div id="pVu"></div></div><div class="plab">Grup boleh melihat <div id="pVg"></div></div><div class="plab">User boleh mengubah <div id="pCu"></div></div><div class="plab">Grup boleh mengubah <div id="pCg"></div></div>` : `<p class="muted small">Token ini tidak boleh melihat daftar user dan grup.</p>`}</div></details>`;
  const one = (id, opts, key, kind, label) => pPick($(id), { options: opts, value: d[key], multi: Array.isArray(d[key]), create: kind && pBuat(kind, label), onChange: (v) => { d[key] = v; pDirty(); } });
  one("#pCor", m.correspondents, "correspondent", "correspondents", "koresponden");
  one("#pTyp", m.document_types, "document_type", "document_types", "jenis dokumen");
  one("#pTag", m.tags, "tags", "tags", "tag");
  one("#pSto", m.storage_paths, "storage_path", "storage_paths", "storage path");
  if (izin) { one("#pVu", m.users, "view_users"); one("#pVg", m.groups, "view_groups"); one("#pCu", m.users, "change_users"); one("#pCg", m.groups, "change_groups"); }
  $("#pTit").oninput = (e) => { d.title = e.target.value; pDirty(); };
  const cre = $("#pCre"), dt = $("#pDate"), fixed = !["auto", "file"].includes(d.created);
  cre.value = fixed ? "date" : d.created; dt.value = fixed ? d.created : new Date().toLocaleDateString("sv"); dt.classList.toggle("hidden", !fixed);
  cre.onchange = dt.onchange = () => { d.created = cre.value === "date" ? dt.value : cre.value; dt.classList.toggle("hidden", cre.value !== "date"); pDirty(); };
  const fol = () => { const f = F.byCode[d.folder]; $("#pFol").textContent = d.folder ? `${d.folder} ${f ? f.name : "(tidak ada lagi)"}` : "Tidak diberi nomor"; $("#pFolX").classList.toggle("hidden", !d.folder); };
  fol();
  $("#pFol").onclick = guard(async () => { const c = await fChoose("Masuk ke folder…"); if (c) { d.folder = c; fol(); pDirty(); } });
  $("#pFolX").onclick = () => { d.folder = ""; fol(); pDirty(); };
  $("#pDup").value = d.duplicate; $("#pDup").onchange = (e) => { d.duplicate = e.target.value; pDirty(); };
  $("#pAsn").onchange = (e) => { d.asn = e.target.checked; pDirty(); };
  $("#pOwn").value = d.owner; if (!$("#pOwn").value) { $("#pOwn").add(new Option(`user #${d.owner}`, d.owner)); $("#pOwn").value = d.owner; }
  $("#pOwn").onchange = (e) => { d.owner = e.target.value; pDirty(); };
  if (wf) $("#pWf").onchange = (e) => {
    const w = m.workflows.find((x) => x.id === +e.target.value); if (!w) return;
    const keep = { inst: d.inst, folder: d.folder, duplicate: d.duplicate };
    P.d = { ...pKosong(d.inst), ...structuredClone(w.data), ...keep };
    pDirty(); pDraw(); toast(`Isian disalin dari workflow "${w.name}".${w.notes.length ? " Catatan: " + w.notes.join("; ") + "." : ""}${w.enabled ? " Workflow ini masih aktif; matikan di Paperless supaya tidak ikut ke dokumen lain." : ""}`, !!w.notes.length);
  };
  pCf();
}
function pCf() {
  const d = P.d;
  $("#pCf").innerHTML = P.meta.custom_fields.map((f) => {
    const on = String(f.id) in d.custom_fields, v = d.custom_fields[f.id];
    const inp = !on ? "" : f.type === "select" ? `<select data-v="${f.id}"><option value="">(kosong)</option>${f.options.map((o) => `<option value="${esc(o.id)}" ${String(v) === String(o.id) ? "selected" : ""}>${esc(o.name)}</option>`).join("")}</select>`
      : f.type === "boolean" ? `<select data-v="${f.id}"><option value="">(kosong)</option><option value="true" ${v === true ? "selected" : ""}>ya</option><option value="false" ${v === false ? "selected" : ""}>tidak</option></select>`
      : f.type === "longtext" ? `<textarea data-v="${f.id}" rows="2">${esc(v)}</textarea>`
      : `<input data-v="${f.id}" type="${{ date: "date", integer: "number", float: "number" }[f.type] || "text"}" ${f.type === "float" ? 'step="any"' : ""} value="${esc(Array.isArray(v) ? v.join(",") : v)}" placeholder="${{ monetary: "IDR150000.00", documentlink: "id dokumen, pisahkan koma", url: "https://…" }[f.type] || "(kosong)"}">`;
    return `<div class="plab"><label class="check" style="margin:0"><input type="checkbox" data-cf="${f.id}" ${on ? "checked" : ""}> ${esc(f.name)}</label>${inp}</div>`;
  }).join("") || `<p class="muted small">Tidak ada custom field (selain Nomor Folder).</p>`;
  $("#pCf").onchange = (e) => {
    const c = e.target.dataset.cf, v = e.target.dataset.v;
    if (c) { e.target.checked ? d.custom_fields[c] = null : delete d.custom_fields[c]; pDirty(); return pCf(); }
    if (!v) return;
    const t = P.meta.custom_fields.find((f) => f.id === +v).type, x = e.target.value;
    d.custom_fields[v] = x === "" ? null : t === "boolean" ? x === "true" : t === "integer" || t === "float" ? Number(x)
      : t === "documentlink" ? x.split(",").map((s) => parseInt(s, 10)).filter(Boolean) : x;
    pDirty();
  };
}

/* ------------------------------------------------------------------ profil */
const pLeave = () => !P.dirty || confirm("Perubahan profil belum disimpan. Buang?");
$("#pList").addEventListener("click", guard(async (e) => {
  const c = e.target.closest("[data-pid]"); if (!c || P.busy || !pLeave()) return;
  await pOpen(P.list.find((p) => p.id === +c.dataset.pid) || null);
}));
$("#pInst").onchange = guard(async (e) => {
  // id koresponden/tag/dst hanya berlaku di satu Paperless
  const n = pKosong(+e.target.value); for (const k of ["title", "created", "asn", "folder", "duplicate"]) n[k] = P.d[k];
  P.d = n; P.dirty = true; await pMeta();
});
$("#pRefresh").onclick = guard(async () => { await pMeta(true); });
async function pSimpan(name, id) {
  const r = await api("/api/profiles" + (id ? "/" + id : ""), { method: id ? "PUT" : "POST", body: { name, data: P.d } });
  P.list = await api("/api/profiles"); P.cur = P.list.find((p) => p.id === r.id); P.dirty = false;
  try { localStorage.setItem("pLast", r.id); } catch {}
  pList(); toast(`Profil "${name}" disimpan.`);
}
$("#pSave").onclick = guard(() => pSimpan(P.cur.name, P.cur.id));
$("#pSaveAs").onclick = guard(async () => { const n = prompt("Nama profil baru:", P.cur ? P.cur.name + " (salinan)" : ""); if (n?.trim()) await pSimpan(n.trim()); });
$("#pDel").onclick = guard(async () => {
  if (!confirm(`Hapus profil "${P.cur.name}"? Dokumen di Paperless tidak berubah.`)) return;
  await api(`/api/profiles/${P.cur.id}`, { method: "DELETE" });
  P.list = await api("/api/profiles"); await pOpen(P.list[0] || null); toast("Profil dihapus.");
});

/* ------------------------------------------------------------------ berkas */
const pSkip = (n) => /^(\.|~\$)/.test(n) || /^(thumbs\.db|desktop\.ini)$/i.test(n);
function pAdd(files) {
  for (const f of files) {
    if (pSkip(f.name) || !f.size) continue;
    const rel = f.rel || f.webkitRelativePath || f.name;
    if (!P.files.some((x) => x.rel === rel && x.file.size === f.size && x.file.lastModified === f.lastModified)) P.files.push({ file: f, rel });
  }
  pFiles();
}
function pFiles() {
  const tot = P.files.reduce((a, x) => a + x.file.size, 0);
  P.files.sort((a, b) => a.rel.localeCompare(b.rel, "id", { numeric: true }));
  $("#pFilesInfo").innerHTML = P.files.length ? `<b>${fmt(P.files.length)}</b> file, ${iSize(tot)} · <a href="#" id="pClear">kosongkan</a>` : "Seret file atau folder ke sini";
  $("#pFileList").innerHTML = P.files.slice(0, 300).map((x, i) => `<div class="small">${esc(x.rel)} <a href="#" data-rm="${i}">✕</a></div>`).join("") + (P.files.length > 300 ? `<div class="small muted">… dan ${fmt(P.files.length - 300)} lagi</div>` : "");
  pList();
}
$("#pDrop").addEventListener("click", (e) => {
  if (P.busy) return;
  if (e.target.id === "pClear") { e.preventDefault(); P.files = []; pFiles(); }
  if (e.target.dataset.rm) { e.preventDefault(); P.files.splice(+e.target.dataset.rm, 1); pFiles(); }
});
$("#pPickFile").onclick = () => $("#pFile").click();
$("#pPickDir").onclick = () => $("#pDir").click();
for (const id of ["#pFile", "#pDir"]) $(id).onchange = (e) => { pAdd([...e.target.files]); e.target.value = ""; };
async function pWalk(entry, base = "") {
  if (entry.isFile) return new Promise((ok) => entry.file((f) => { f.rel = base + f.name; ok([f]); }, () => ok([])));
  if (pSkip(entry.name)) return [];
  const rd = entry.createReader(), out = [];
  for (;;) {
    const l = await new Promise((ok) => rd.readEntries(ok, () => ok([]))); if (!l.length) break;
    for (const e of l) out.push(...await pWalk(e, base + entry.name + "/"));
  }
  return out;
}
$("#page-pipeline").addEventListener("dragover", (e) => { e.preventDefault(); if (!P.busy) $("#pDrop").classList.add("drop"); });
$("#page-pipeline").addEventListener("dragleave", (e) => { if (!e.relatedTarget || !$("#page-pipeline").contains(e.relatedTarget)) $("#pDrop").classList.remove("drop"); });
$("#page-pipeline").addEventListener("drop", guard(async (e) => {
  e.preventDefault(); $("#pDrop").classList.remove("drop"); if (P.busy) return;
  const ents = [...e.dataTransfer.items].map((i) => i.webkitGetAsEntry?.()).filter(Boolean), plain = [...e.dataTransfer.files];
  if (!ents.length) return pAdd(plain);
  for (const x of ents) pAdd(await pWalk(x));
}));
window.addEventListener("beforeunload", (e) => { if (P.busy) e.preventDefault(); });

$("#pGo").onclick = guard(async () => {
  const q = [...P.files], inst = INST.find((i) => i.id === P.d.inst); if (!q.length) return;
  if (P.d.duplicate === "apply" && !confirm("Isian ini akan menimpa metadata dokumen kembar yang sudah ada di Paperless. Lanjutkan?")) return;
  P.busy = true; pList();
  const bar = $("#pBar"), msg = $("#pMsg"); $("#pProg").classList.remove("hidden"); bar.style.width = "0"; msg.textContent = "Memeriksa isian…";
  let bid = null;
  try {
    bid = (await api("/api/pipeline/batch", { method: "POST", body: { profil: P.cur ? P.cur.name + (P.dirty ? " (diubah)" : "") : "", data: P.d } })).id;
    let done = 0, next = 0;
    const gagal = [], tot = q.reduce((a, x) => a + x.file.size, 0); let sent = 0;
    const kerja = async () => {
      while (next < q.length) {
        const i = next++, x = q[i];
        for (let t = 1; ; t++) {
          try { await api(`/api/pipeline/batch/${bid}/${i + 1}?filename=${encodeURIComponent(x.file.name)}&mtime=${x.file.lastModified / 1000}`, { method: "PUT", raw: x.file }); break; }
          catch (e) { if (e.message === "belum login") throw e; if (t >= 3) { gagal.push(`${x.rel}: ${e.message}`); break; } await new Promise((r) => setTimeout(r, 2000 * t)); }
        }
        done++; sent += x.file.size; bar.style.width = Math.round(sent / tot * 100) + "%"; msg.textContent = `Mengunggah ke portal ${fmt(done)}/${fmt(q.length)}. Jangan tutup halaman sampai selesai.`;
      }
    };
    await Promise.all([kerja(), kerja(), kerja()]);
    if (gagal.length && !confirm(`${gagal.length} file gagal sampai ke portal:\n${gagal.slice(0, 8).join("\n")}\n\nLanjutkan dengan ${q.length - gagal.length} file lainnya?`)) throw new Error("Dibatalkan; tidak ada yang dikirim ke Paperless.");
    const { id } = await api(`/api/pipeline/batch/${bid}/start`, { method: "POST" });
    bid = null; P.files = []; P.busy = false; pFiles(); toast(`Dikirim ke ${inst?.name}. Halaman boleh ditutup.`); go("job-" + id);
  } finally {
    P.busy = false; $("#pProg").classList.add("hidden"); pList();
    if (bid) api(`/api/pipeline/batch/${bid}`, { method: "DELETE" }).catch(() => {});
  }
});
boot();
