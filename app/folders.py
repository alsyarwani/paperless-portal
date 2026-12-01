"""Peta folder: pohon bernomor (001, 001.002, ...) yang isinya tinggal di Paperless dan Immich.

Portal hanya menyimpan nomor + nama folder. Nomor ditulis ke custom field Paperless (teks) dan tag Immich,
jadi pengelompokan tetap ada di Paperless/Immich walau portal hilang.
"""
import hashlib
import json
import mimetypes
import os
import re
import threading
from datetime import datetime, timedelta, timezone

from . import db
from .immich import DIRECT, Immich
from .paperless import Paperless, PaperlessError, duplicate_of

FIELD = os.environ.get("FOLDER_FIELD", "Nomor Folder")
MAX_DEPTH = 5
CODE_RE = re.compile(r"^(?!000)[0-9]{3}(\.(?!000)[0-9]{3}){0,%d}$" % (MAX_DEPTH - 1))
BULK = 100
_lock = threading.RLock()     # semua perubahan peta berurutan
_field_ids = {}               # (url, token) -> id custom field


class FolderError(ValueError):
    pass


# ------------------------------------------------------------------ peta
def valid(code):
    if not CODE_RE.match(code or ""):
        raise FolderError(f"Nomor folder tidak sah: {code!r}")
    return code


def parent_of(code):
    return code.rpartition(".")[0]


def depth(code):
    return code.count(".") + 1


def under(code, root):
    return code == root or code.startswith(root + ".")


def tree():
    with db.conn() as c:
        return [dict(r) for r in c.execute("SELECT code, name, note, moving_to FROM folders ORDER BY code")]


def get(code):
    with db.conn() as c:
        r = c.execute("SELECT code, name, note, moving_to FROM folders WHERE code=?", (code,)).fetchone()
    if not r:
        raise FolderError(f"Folder {code} tidak ada")
    return dict(r)


def subtree(code):
    return [f for f in tree() if under(f["code"], code)]


def path_name(code, names=None):
    names = names or {f["code"]: f["name"] for f in tree()}
    parts = code.split(".")
    return " / ".join(names.get(".".join(parts[:i + 1]), "?") for i in range(len(parts)))


def _moving():
    return [f for f in tree() if f["moving_to"]]


def _ensure_not_moving(code):
    """Folder yang pindahnya belum tuntas (asal maupun tujuan) tidak boleh diubah dulu."""
    for f in _moving():
        if under(code, f["code"]) or under(f["code"], code) or under(code, f["moving_to"]):
            raise FolderError(f"Pemindahan folder {f['code']} ke {f['moving_to']} belum selesai; lanjutkan dulu")


def _next_code(parent):
    """Nomor terkecil yang belum terpakai, di peta maupun sebagai tujuan pemindahan tertunda."""
    used = {f["code"] for f in tree()} | {f["moving_to"] for f in _moving()}
    for n in range(1, 1000):
        code = f"{parent}.{n:03d}" if parent else f"{n:03d}"
        if code not in used:
            return code
    raise FolderError("Nomor 001-999 di tingkat ini sudah habis")


def _check_name(parent, name, skip=None):
    name = name.strip()
    if not name:
        raise FolderError("Nama folder wajib diisi")
    for f in tree():
        if f["code"] != skip and parent_of(f["code"]) == parent and f["name"].lower() == name.lower():
            raise FolderError(f"Sudah ada folder \"{f['name']}\" ({f['code']}) di tempat yang sama")
    return name


def create(parent, name, number=None, note=""):
    with _lock:
        if parent:
            get(valid(parent))
            _ensure_not_moving(parent)
            if depth(parent) >= MAX_DEPTH:
                raise FolderError(f"Kedalaman maksimal {MAX_DEPTH} tingkat")
        name = _check_name(parent, name)
        if number:
            code = valid(f"{parent}.{int(number):03d}" if parent else f"{int(number):03d}")
            if any(f["code"] == code for f in tree()) or any(f["moving_to"] == code for f in _moving()):
                raise FolderError(f"Nomor {code} sudah dipakai")
        else:
            code = _next_code(parent)
        with db.conn() as c:
            c.execute("INSERT INTO folders(code,name,note,created) VALUES(?,?,?,?)", (code, name, note, db.now()))
        return get(code)


def rename(code, name, note=""):
    with _lock:
        get(code)
        name = _check_name(parent_of(code), name, skip=code)
        with db.conn() as c:
            c.execute("UPDATE folders SET name=?, note=? WHERE code=?", (name, note, code))
        return get(code)


# ------------------------------------------------------------------ backend
def client_for(inst_id, timeout=60):
    inst = db.get_instance(inst_id, with_token=True)
    if not inst:
        raise FolderError(f"instance {inst_id} tidak ada")
    cls = Immich if inst["kind"] == "immich" else Paperless
    return cls(inst["url"], inst["token"], inst["name"], bool(inst["verify_tls"]), timeout)


def field_id(pl, create_missing=False):
    key = (pl.base, pl.s.headers["Authorization"])
    if key in _field_ids:
        return _field_ids[key]
    f = next((x for x in pl.all("/api/custom_fields/") if x["name"].lower() == FIELD.lower()), None)
    if f and f["data_type"] != "string":
        raise PaperlessError(f"[{pl.name}] custom field \"{FIELD}\" harus bertipe Teks (string), bukan {f['data_type']}")
    if not f:
        if not create_missing:
            return None
        f = pl.post("/api/custom_fields/", json={"name": FIELD, "data_type": "string"}).json()
    _field_ids[key] = f["id"]
    return f["id"]


def forget_fields():
    _field_ids.clear()


def _cf_query(fid, code, recursive):
    if code is None:  # belum dikelompokkan
        return ["OR", [[fid, "exists", False], [fid, "isnull", True], [fid, "exact", ""]]]
    exact = [fid, "exact", code]
    return ["OR", [exact, [fid, "istartswith", code + "."]]] if recursive else exact


def _itag(code):
    return f"{FIELD}/{code.replace('.', '/')}"


def _leaf(code):
    return f"{_itag(code)}/{DIRECT}"


def _code_from_tags(tags):
    for t in tags or []:
        v = t.get("value", "")
        if v.startswith(FIELD + "/") and v.endswith("/" + DIRECT):
            return v[len(FIELD) + 1:-len(DIRECT) - 1].replace("/", ".")
    return None


def _doc_item(inst, pl, d, fid):
    hit = d.get("__search_hit__") or {}
    code = next((f["value"] for f in d.get("custom_fields") or [] if f["field"] == fid), None)
    return {"inst": inst["id"], "kind": "paperless", "id": str(d["id"]), "title": d["title"],
            "file": d.get("original_file_name"), "created": (d.get("created") or "")[:10],
            "type": "dokumen", "link": pl.doc_url(d["id"]), "code": code or None,
            "highlights": hit.get("highlights") or ""}


def _asset_item(inst, im, a):
    return {"inst": inst["id"], "kind": "immich", "id": a["id"], "title": a["originalFileName"],
            "file": a["originalFileName"],
            "created": (a.get("localDateTime") or a.get("fileCreatedAt") or "")[:10],
            "type": "video" if a.get("type") == "VIDEO" else "foto", "link": im.link(a["id"]),
            "code": _code_from_tags(a.get("tags")), "highlights": ""}


def _ref_items(inst, cl, refs, fid, query):
    """Isi rujukan; yang sudah tidak terbaca tetap ditampilkan supaya tidak hilang diam-diam."""
    found = {}
    ids = [r["item"] for r in refs]
    if isinstance(cl, Immich):
        for i in dict.fromkeys(ids):
            try:
                found[i] = _asset_item(inst, cl, cl.asset(i))
            except PaperlessError as e:
                if not re.search(r"-> (400|403|404):", str(e)):
                    raise
        if query:
            found = {k: v for k, v in found.items() if query.lower() in v["title"].lower()}
    else:
        for i in range(0, len(ids), BULK):
            p = {"id__in": ",".join(ids[i:i + BULK]), "page_size": BULK, "truncate_content": "true"}
            if query:
                p["query"] = query
            for d in cl.get("/api/documents/", params=p).json().get("results", []):
                found[str(d["id"])] = _doc_item(inst, cl, d, fid)
    out = []
    for r in refs:
        it = found.get(r["item"])
        if it:
            out.append({**it, "ref": r["code"], "home": it["code"], "code": r["code"]})
        elif not query:
            out.append({"inst": inst["id"], "kind": inst["kind"], "id": r["item"], "title": r["title"] or r["item"], "file": None,
                        "created": "", "type": "dokumen" if inst["kind"] == "paperless" else "foto", "highlights": "", "link": "",
                        "code": r["code"], "home": None, "ref": r["code"], "missing": True})
    return out


def _list_own(inst, code, recursive=False, page=1, size=50, query=None, everywhere=False):
    """Isi satu folder di satu instance. code None = belum dikelompokkan; everywhere = tanpa batas folder."""
    out = {"id": inst["id"], "name": inst["name"], "kind": inst["kind"], "results": [], "count": 0, "has_more": False}
    cl = client_for(inst["id"], 30)
    if inst["kind"] == "immich":
        if everywhere:
            tag_ids = []
        elif code is None:
            tag_ids = None
        else:
            tid = cl.tags().get(_itag(code) if recursive else _leaf(code))
            if not tid:
                return out
            tag_ids = [tid]
        items, out["has_more"] = cl.search(tag_ids, page, size, query)
        if query and items:  # hasil pencarian Immich tidak memuat tag; ambil supaya lokasi foldernya tampil
            for i, a in enumerate(items):
                if not a.get("tags"):
                    items[i] = cl.asset(a["id"])
        out["results"] = [_asset_item(inst, cl, a) for a in items]
        out["count"] = None  # Immich tidak memberi jumlah total
        return out
    fid = field_id(cl)
    params = {"page": page, "page_size": size, "truncate_content": "true"}
    if not everywhere:
        if fid is None and code is not None:
            return out
        if fid is not None:
            params["custom_field_query"] = json.dumps(_cf_query(fid, code, recursive))
    if query:
        params["query"] = query
    else:
        params["ordering"] = "title"
    data = cl.get("/api/documents/", params=params).json()
    out["count"] = data.get("count", 0)
    out["has_more"] = bool(data.get("next"))
    out["results"] = [_doc_item(inst, cl, d, fid) for d in data.get("results", [])]
    return out


def list_items(inst, code, recursive=False, page=1, size=50, query=None, everywhere=False):
    """Seperti _list_own, ditambah rujukan (di halaman pertama)."""
    out = _list_own(inst, code, recursive, page, size, query, everywhere)
    if everywhere or code is None:
        mine = {}
        for r in _refs("inst=?", (inst["id"],)):
            mine.setdefault(r["item"], r["code"])
        if code is None and not everywhere:     # sudah dirujuk sebuah folder = sudah dikelompokkan
            out["results"] = [x for x in out["results"] if x["id"] not in mine]
        else:
            for x in out["results"]:
                x["code"] = x["code"] or mine.get(x["id"])
        return out
    if page > 1:
        return out
    refs = [r for r in _refs("inst=? AND (code=? OR code LIKE ?)", (inst["id"], code, code + ".%" if recursive else code))]
    if refs:
        cl = client_for(inst["id"], 30)
        items = _ref_items(inst, cl, refs, None if isinstance(cl, Immich) else field_id(cl), query)
        have = {x["id"] for x in out["results"]}
        items = [x for x in items if x["id"] not in have]
        out["results"] += items
        if out["count"] is not None:
            out["count"] += len(items)
    return out


def _paperless_docs(pl, code):
    fid = field_id(pl)
    if fid is None:
        return []
    return [d["id"] for d in pl.all("/api/documents/", {
        "custom_field_query": json.dumps(_cf_query(fid, code, False)), "truncate_content": "true"})]


def _set_paperless(pl, ids, code):
    fid = field_id(pl, create_missing=code is not None)
    if fid is None:
        return
    for i in range(0, len(ids), BULK):
        pl.bulk_edit(ids[i:i + BULK], "modify_custom_fields", {
            "add_custom_fields": {str(fid): code} if code else {},
            "remove_custom_fields": [] if code else [fid]})


def _set_immich(im, ids, code):
    """Tempel nomor baru dulu, baru lepas yang lama: kalau putus di tengah, aset tidak pernah kehilangan nomor."""
    new = _leaf(code) if code else None
    if new:
        tid = im.upsert_tag(new)
        for i in range(0, len(ids), BULK):
            im.tag_assets(tid, ids[i:i + BULK])
    drop = {}
    for aid in ids:
        for t in im.asset(aid).get("tags") or []:
            if t["value"].startswith(FIELD + "/") and t["value"] != new:
                drop.setdefault(t["id"], []).append(aid)
    for tid, aids in drop.items():
        im.untag_assets(tid, aids)


def assign(code, items):
    """items: [{inst, id}]. code None = keluarkan dari folder. Return daftar kesalahan per instance."""
    with _lock:
        if code is not None:
            get(valid(code))
            _ensure_not_moving(code)
        groups, n_ref = {}, 0
        with db.conn() as c:
            for it in items:
                if not it.get("ref"):
                    groups.setdefault(it["inst"], []).append(it["id"])
                    continue
                key = (it["ref"], it["inst"], it["id"])      # yang dipindah/dikeluarkan rujukannya, bukan filenya
                if code is None:
                    c.execute("DELETE FROM refs WHERE code=? AND inst=? AND item=?", key)
                elif code != it["ref"]:
                    c.execute("UPDATE OR REPLACE refs SET code=? WHERE code=? AND inst=? AND item=?", (code, *key))
                n_ref += 1
        done, errors = n_ref, []
        for iid, ids in groups.items():
            try:
                cl = client_for(iid)
                if isinstance(cl, Immich):
                    _set_immich(cl, ids, code)
                else:
                    _set_paperless(cl, [int(i) for i in ids], code)
                done += len(ids)
            except Exception as e:  # noqa
                errors.append(str(e)[:300])
        return {"done": done, "errors": errors}


# ------------------------------------------------------------------ hapus & pindah
def _targets():
    """Semua instance, termasuk yang tidak aktif: nomor di sana pun harus ikut diperiksa/diubah."""
    return [(i, client_for(i["id"])) for i in db.list_instances()]


def _probe_all(targets):
    for inst, cl in targets:
        try:
            cl.version()
        except Exception as e:  # noqa
            raise FolderError(f"{inst['name']} tidak bisa dihubungi, jadi isinya tidak bisa dipastikan. "
                              f"Nyalakan atau hapus instance itu dari portal dulu. ({str(e)[:120]})")


def delete(code):
    """Hanya folder kosong: tanpa subfolder dan tanpa file di instance mana pun."""
    with _lock:
        get(code)
        _ensure_not_moving(code)
        if len(subtree(code)) > 1:
            raise FolderError("Folder masih punya subfolder")
        targets = _targets()
        _probe_all(targets)
        for inst, _ in targets:
            r = list_items(inst, code, recursive=True, size=1)
            if r["results"]:
                raise FolderError(f"Folder masih berisi file di {inst['name']}")
        with db.conn() as c:
            if c.execute("SELECT 1 FROM refs WHERE code=?", (code,)).fetchone():
                raise FolderError("Folder masih berisi rujukan")
            if c.execute("SELECT 1 FROM blocked WHERE code=? UNION SELECT 1 FROM sent WHERE code=?", (code, code)).fetchone():
                raise FolderError("Folder masih punya catatan di Rekap duplikat; selesaikan atau hapus catatannya dulu")
            c.execute("DELETE FROM kept WHERE code=?", (code,))
            c.execute("DELETE FROM folders WHERE code=?", (code,))


def move(code, new_parent):
    """Pindah folder beserta subfolder: nomor berubah, dan nomor di semua file ikut ditulis ulang.
    Bisa diulang: kalau terputus, panggil resume(code)."""
    with _lock:
        get(valid(code))
        _ensure_not_moving(code)
        if new_parent:
            get(valid(new_parent))
            _ensure_not_moving(new_parent)
            if under(new_parent, code):
                raise FolderError("Folder tidak bisa dipindah ke dalam dirinya sendiri")
        if new_parent == parent_of(code):
            raise FolderError("Folder sudah ada di situ")
        _check_name(new_parent, get(code)["name"])
        deepest = max(depth(f["code"]) for f in subtree(code)) - depth(code) + 1
        if (depth(new_parent) if new_parent else 0) + deepest > MAX_DEPTH:
            raise FolderError(f"Hasil pemindahan melebihi {MAX_DEPTH} tingkat")
        targets = _targets()
        _probe_all(targets)
        new = _next_code(new_parent)
        with db.conn() as c:
            c.execute("UPDATE folders SET moving_to=? WHERE code=?", (new, code))
        return _run_move(code, new, targets)


def resume(code):
    with _lock:
        f = get(valid(code))
        if not f["moving_to"]:
            raise FolderError("Tidak ada pemindahan tertunda")
        targets = _targets()
        _probe_all(targets)
        return _run_move(code, f["moving_to"], targets)


def _run_move(code, new, targets):
    n = 0
    codes = [f["code"] for f in subtree(code)]
    for old in codes:
        dst = new + old[len(code):]
        for _, cl in targets:
            if isinstance(cl, Immich):
                tid = cl.tags().get(_leaf(old))
                ids = [a["id"] for a in cl.iter_assets(tid)] if tid else []
                if ids:
                    _set_immich(cl, ids, dst)
            else:
                ids = _paperless_docs(cl, old)
                if ids:
                    _set_paperless(cl, ids, dst)
            n += len(ids)
    with db.conn() as c:
        for old in codes:
            c.execute("UPDATE folders SET code=?, moving_to=NULL WHERE code=?", (new + old[len(code):], old))
            for t in ("refs", "blocked", "sent", "kept"):
                c.execute(f"UPDATE {t} SET code=? WHERE code=?", (new + old[len(code):], old))
    return {"code": new, "files": n}


# ------------------------------------------------------------------ unggah
class _Multipart:
    """Badan multipart yang dibaca bertahap dari disk, supaya video besar tidak dimuat ke RAM."""

    def __init__(self, fields, fname, path, file_field):
        import io
        import uuid
        b = uuid.uuid4().hex
        self.content_type = f"multipart/form-data; boundary={b}"
        safe = re.sub(r'[\r\n"\\]', "_", fname)
        head = "".join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n' for k, v in (fields.items() if isinstance(fields, dict) else fields))
        head += (f'--{b}\r\nContent-Disposition: form-data; name="{file_field}"; filename="{safe}"\r\n'
                 f'Content-Type: {mimetypes.guess_type(fname)[0] or "application/octet-stream"}\r\n\r\n')
        h, t = head.encode(), f"\r\n--{b}--\r\n".encode()
        self.parts = [io.BytesIO(h), open(path, "rb"), io.BytesIO(t)]
        self.len = len(h) + os.path.getsize(path) + len(t)

    def __len__(self):
        return self.len

    def read(self, n=-1):
        if n is None or n < 0:
            return b"".join(p.read() for p in self.parts)
        for p in self.parts:
            d = p.read(n)
            if d:
                return d
        return b""

    def close(self):
        self.parts[1].close()


def _sums(path):
    out = {}
    for algo in ("sha256", "md5"):
        with open(path, "rb") as f:
            out[algo] = hashlib.file_digest(f, algo).hexdigest()
    return out


def _same_id(pl, sums):
    """Dokumen dengan isi berkas identik. Paperless v3 memakai SHA-256, versi lama MD5; v3 bisa menerima berkas
    kembar tanpa menolak, jadi harus diperiksa sebelum dikirim."""
    v = pl.version().split(".")[0]
    for algo in ("sha256",) if v.isdigit() and int(v) >= 3 else ("sha256", "md5"):
        found = pl.find_by_checksum(sums.get(algo))
        if found:
            return found
    return None


def siblings(inst_id):
    """[(id, klien)]: instance itu sendiri, lalu token lain di server yang sama (mungkin punya hak baca lebih luas)."""
    me = db.get_instance(inst_id)
    if not me:
        raise FolderError(f"instance {inst_id} tidak ada")
    sama = [i["id"] for i in db.active_instances(me["kind"])
            if i["id"] != inst_id and i["url"].lower() == me["url"].lower()]
    return [(i, client_for(i)) for i in [inst_id] + sama]


def find_same(inst_id, sums, dup=None):
    """(instance, klien, dokumen) kembaran yang BISA DIBACA program, atau None. dup = nomor yang disebut Paperless."""
    for n, (iid, pl) in enumerate(siblings(inst_id)):
        try:
            doc = _same_id(pl, sums)
            if doc:
                return iid, pl, pl.get(f"/api/documents/{doc}/").json()
        except Exception:  # noqa  token lain yang rusak tidak boleh menggagalkan unggahan
            if n == 0:
                raise
        if dup:
            try:
                return iid, pl, pl.get(f"/api/documents/{dup}/").json()
            except PaperlessError as e:
                if not re.search(r"-> (403|404):", str(e)):
                    raise
            except Exception:  # noqa
                if n == 0:
                    raise
    return None


def add_ref(code, inst_id, item, title):
    with db.conn() as c:
        c.execute("INSERT OR REPLACE INTO refs(code,inst,item,title,created) VALUES(?,?,?,?,?)",
                  (code, inst_id, str(item), title or "", db.now()))


def _refs(where="1", args=()):
    with db.conn() as c:
        return [dict(r) for r in c.execute(f"SELECT * FROM refs WHERE {where} ORDER BY title", args)]


def place(code, iid, pl, d):
    """Masukkan dokumen yang sudah ada ke folder tanpa menyalin: tulis nomor kalau boleh, kalau tidak catat rujukan."""
    doc = str(d["id"])
    with _lock:
        get(valid(code))
        _ensure_not_moving(code)
        fid = field_id(pl)
        old = next((f["value"] for f in d.get("custom_fields") or [] if f["field"] == fid), None)
        if old == code or _refs("code=? AND item=? AND inst IN (%s)" % ",".join(str(i) for i, _ in siblings(iid)), (code, doc)):
            return {"status": "duplikat", "id": doc, "inst": iid, "message": "sudah ada di folder ini"}
        if old:
            add_ref(code, iid, doc, d.get("title"))
            return {"status": "duplikat", "id": doc, "inst": iid,
                    "message": f"sudah ada di folder {old} ({path_name(old)}); folder ini merujuk ke dokumen itu"}
        if d.get("user_can_change", True):
            try:
                _set_paperless(pl, [d["id"]], code)
                return {"status": "duplikat", "id": doc, "inst": iid, "message": "sudah ada di Paperless; diberi nomor folder ini"}
            except PaperlessError as e:
                if "-> 403:" not in str(e):
                    raise
        add_ref(code, iid, doc, d.get("title"))
        return {"status": "duplikat", "id": doc, "inst": iid,
                "message": "sudah ada di Paperless (hanya hak baca); folder ini merujuk ke dokumen itu"}


def settle(code, inst_id, sums, name, dup, trash=False):
    """Paperless menolak karena kembar: rujuk kalau kembarannya terbaca, kalau tidak masukkan ke rekap."""
    hit = find_same(inst_id, sums, dup)
    with db.conn() as c:
        if not hit:
            c.execute("INSERT INTO blocked(code,inst,dup,name,sha,trash,created) VALUES(?,?,?,?,?,?,?) ON CONFLICT(code,inst,sha) "
                      "DO UPDATE SET dup=excluded.dup, name=excluded.name, trash=excluded.trash",
                      (code, inst_id, str(dup or ""), name, json.dumps(sums, sort_keys=True), int(trash), db.now()))
    if not hit:
        return {"status": "tertahan", "message": f"kembar dengan dokumen #{dup} yang "
                + ("ada di sampah" if trash else "tidak bisa dibaca program") + "; dicatat di Rekap duplikat"}
    r = place(code, *hit)
    _drop_blocked(code, inst_id, sums)
    return r


def _drop_blocked(code, inst_id, sums):
    with db.conn() as c:
        c.execute("DELETE FROM blocked WHERE code=? AND inst=? AND sha=?", (code, inst_id, json.dumps(sums, sort_keys=True)))


def list_blocked():
    names = {f["code"]: f["name"] for f in tree()}
    insts = {i["id"]: i for i in db.list_instances()}
    with db.conn() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM blocked ORDER BY code, name")]
        n = c.execute("SELECT COUNT(*) FROM sent").fetchone()[0]
    for r in rows:
        inst = insts.get(r["inst"])
        r.pop("sha")
        r["path"] = path_name(r["code"], names)
        r["inst_name"] = inst["name"] if inst else "?"
        r["link"] = f"{inst['url']}/documents/{r['dup']}/details" if inst and r["dup"] else ""
    return {"rows": rows, "pending": n}


def delete_blocked(ids):
    with db.conn() as c:
        c.executemany("DELETE FROM blocked WHERE id=?", [(i,) for i in ids])


def recheck():
    """Periksa lagi isi rekap (mis. setelah hak baca diberikan) dan kiriman yang hasilnya belum sempat dibaca."""
    with db.conn() as c:
        c.execute("DELETE FROM sent WHERE created < ?", ((datetime.now() - timedelta(days=7)).isoformat(),))
        sent = [dict(r) for r in c.execute("SELECT inst, task FROM sent")]
        rows = [dict(r) for r in c.execute("SELECT * FROM blocked ORDER BY id")]
    out = {"resolved": 0, "left": 0, "errors": []}
    for s in sent:
        try:
            task_status(s["inst"], s["task"])
        except Exception as e:  # noqa
            out["errors"].append(str(e)[:200])
    for r in rows:
        try:
            hit = find_same(r["inst"], json.loads(r["sha"]), int(r["dup"]) if r["dup"] else None)
            if hit:
                place(r["code"], *hit)
                delete_blocked([r["id"]])
                out["resolved"] += 1
                continue
        except Exception as e:  # noqa
            out["errors"].append(f"{r['name']}: {str(e)[:200]}")
        out["left"] += 1
        with db.conn() as c:
            c.execute("UPDATE blocked SET checked=? WHERE id=?", (db.now(), r["id"]))
    out["errors"] = list(dict.fromkeys(out["errors"]))[:20]
    return out


# ------------------------------------------------------------------ satu file di beberapa folder
def _group(inst_id):
    """Instance (id terkecil sebagai wakil) yang servernya sama."""
    insts = {i["id"]: i for i in db.list_instances()}
    me = insts.get(inst_id)
    if not me:
        raise FolderError(f"instance {inst_id} tidak ada")
    return sorted(i for i, x in insts.items() if x["kind"] == me["kind"] and x["url"].lower() == me["url"].lower())


def list_multi():
    """File yang tampil di lebih dari satu folder, untuk diputuskan: lepas salah satu atau biarkan."""
    names, errors, found = {f["code"]: f["name"] for f in tree()}, [], {}
    insts = {i["id"]: i for i in db.list_instances()}
    by_inst = {}
    for r in _refs():
        by_inst.setdefault(r["inst"], []).append(r)
    for iid, refs in by_inst.items():
        inst = insts[iid]
        try:
            cl = client_for(iid, 30)
            items = _ref_items(inst, cl, refs, None if isinstance(cl, Immich) else field_id(cl), None)
        except Exception as e:  # noqa
            errors.append(f"{inst['name']}: {str(e)[:200]}")
            continue
        for it in items:
            g = _group(iid)[0]
            x = found.setdefault((g, it["id"]), {"inst": iid, "inst_name": inst["name"], "id": it["id"], "kind": it["kind"],
                                                 "type": it["type"], "title": it["title"], "link": it["link"], "missing": True, "home": None, "codes": set()})
            x["codes"].add(it["ref"])
            if not it.get("missing"):
                x.update(inst=iid, inst_name=inst["name"], title=it["title"], link=it["link"], type=it["type"], missing=False,
                         home=it["home"] or x["home"])
    with db.conn() as c:
        kept = {(r["code"], r["inst"], r["item"]) for r in c.execute("SELECT * FROM kept")}
    out = []
    for (g, item), x in found.items():
        codes = x.pop("codes") | ({x["home"]} if x["home"] else set())
        if len(codes) < 2:
            continue
        x["places"] = [{"code": k, "path": path_name(k, names), "home": k == x["home"]} for k in sorted(codes)]
        x["kept"] = all((k, g, item) in kept for k in codes)      # folder baru menyusul -> perlu diputuskan lagi
        out.append(x)
    return {"rows": sorted(out, key=lambda x: x["title"].lower()), "errors": errors}


def keep_multi(items, keep):
    with db.conn() as c:
        for it in items:
            g = _group(it["inst"])[0]
            c.execute("DELETE FROM kept WHERE inst=? AND item=?", (g, it["id"]))
            if keep:
                c.executemany("INSERT INTO kept(code,inst,item) VALUES(?,?,?)", [(valid(k), g, it["id"]) for k in set(it["codes"])])


def detach(inst_id, item, code):
    """Lepas file dari satu folder; filenya sendiri dan tempatnya di folder lain tidak berubah."""
    with _lock:
        get(valid(code))
        _ensure_not_moving(code)
        grp = _group(inst_id)
        mark = ",".join(map(str, grp))
        refs = _refs(f"item=? AND inst IN ({mark})", (item,))
        cl = client_for(inst_id)
        if isinstance(cl, Immich):
            home = _code_from_tags(cl.asset(item).get("tags"))
        else:
            try:
                d = cl.get(f"/api/documents/{int(item)}/").json()
            except PaperlessError as e:
                if not re.search(r"-> (403|404):", str(e)):
                    raise
                d = {}        # rujukan putus
            fid = field_id(cl)
            home = next((f["value"] for f in d.get("custom_fields") or [] if f["field"] == fid), None)
        others = sorted({r["code"] for r in refs} - {code})
        if not others and (not home or home == code):
            raise FolderError("Ini satu-satunya folder file itu; pakai Keluarkan dari folder di halaman Folder")
        if home == code:          # nomornya diserahkan ke folder lain supaya tetap tercatat di Paperless/Immich
            _ensure_not_moving(others[0])
            if isinstance(cl, Immich):
                _set_immich(cl, [item], others[0])
            else:
                _set_paperless(cl, [int(item)], others[0])
            drop = [code, others[0]]
        else:
            drop = [code]
        with db.conn() as c:
            for k in drop:
                c.execute(f"DELETE FROM refs WHERE code=? AND item=? AND inst IN ({mark})", (k, item))
            c.execute("DELETE FROM kept WHERE code=? AND item=? AND inst=?", (code, item, grp[0]))


def _immich_duplikat(im, inst_id, asset_id, code):
    a = im.asset(asset_id)
    old = _code_from_tags(a.get("tags"))
    if old and old != code:
        add_ref(code, inst_id, asset_id, a.get("originalFileName"))
        return {"status": "duplikat", "id": asset_id,
                "message": f"sudah ada di folder {old} ({path_name(old)}); folder ini merujuk ke file itu"}
    im.tag_assets(im.upsert_tag(_leaf(code)), [asset_id])
    return {"status": "duplikat", "id": asset_id,
            "message": "sudah ada di folder ini" if old else "sudah ada di Immich; diberi nomor folder ini"}


def upload(code, inst_id, path, filename, mtime=None, source=None):
    get(valid(code))
    _ensure_not_moving(code)
    cl = client_for(inst_id, 600)
    if isinstance(cl, Immich):
        ada = cl.find_same(path)
        if ada and ada.get("isTrashed"):
            return {"status": "duplikat", "message": "ada di sampah Immich; pulihkan di sana dulu"}
        if ada:
            return _immich_duplikat(cl, inst_id, ada["assetId"], code)
        ts = datetime.fromtimestamp(mtime or datetime.now().timestamp(), timezone.utc)
        iso = ts.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ts.microsecond // 1000:03d}Z"
        fields = {"fileCreatedAt": iso, "fileModifiedAt": iso, "filename": filename}
        if int(cl.version().split(".")[0]) < 3:  # wajib di Immich lama
            fields.update(deviceAssetId=f"portal-{filename}-{iso}", deviceId="paperless-portal")
        body = _Multipart(fields, filename, path, "assetData")
        try:
            r = cl.json("POST", "/assets", data=body, headers={"Content-Type": body.content_type})
        finally:
            body.close()
        if r["status"] == "duplicate":
            return _immich_duplikat(cl, inst_id, r["id"], code)
        cl.tag_assets(cl.upsert_tag(_leaf(code)), [r["id"]])
        return {"status": "ok", "id": r["id"], "message": ""}
    fid = field_id(cl, create_missing=True)
    sums = _sums(path)
    hit = find_same(inst_id, sums)
    if hit:
        r = place(code, *hit)
        _drop_blocked(code, inst_id, sums)
        return r
    body = _Multipart({"custom_fields": json.dumps({str(fid): code})}, filename, path, "document")
    try:
        task = cl.post("/api/documents/post_document/", data=body, timeout=600,
                       headers={"Content-Type": body.content_type}).json()
    finally:
        body.close()
    with db.conn() as c:
        c.execute("INSERT OR REPLACE INTO sent(task,inst,code,name,sha,created) VALUES(?,?,?,?,?,?)",
                  (task, inst_id, code, source or filename, json.dumps(sums, sort_keys=True), db.now()))
    return {"status": "proses", "task": task, "message": "sedang diproses Paperless"}


def task_status(inst_id, task_id):
    pl = client_for(inst_id, 20)
    res = pl.get("/api/tasks/", params={"task_id": task_id}).json()
    res = res.get("results", []) if isinstance(res, dict) else res
    t = next((x for x in res if x.get("task_id") == task_id), None)
    st = (t or {}).get("status", "PENDING").upper()
    if st not in ("SUCCESS", "FAILURE", "REVOKED"):
        return {"status": "proses"}
    with db.conn() as c:
        s = c.execute("SELECT * FROM sent WHERE inst=? AND task=?", (inst_id, task_id)).fetchone()
    dup = duplicate_of(t.get("result"))
    if dup and not s:     # hasilnya sudah dibaca lebih dulu (tab lain / Periksa ulang)
        return {"status": "duplikat", "message": f"kembar dengan dokumen #{dup}; kalau tidak terbaca, ada di Rekap duplikat"}
    if dup:
        r = settle(s["code"], inst_id, json.loads(s["sha"]), s["name"], dup, in_trash(t))
    elif st == "SUCCESS" and not dup:
        r = {"status": "ok"}
        if s:
            _drop_blocked(s["code"], inst_id, json.loads(s["sha"]))
    else:
        r = {"status": "gagal", "message": str(t.get("result") or "")[:300]}
    with db.conn() as c:
        c.execute("DELETE FROM sent WHERE inst=? AND task=?", (inst_id, task_id))
    return r


def in_trash(t):
    return "in the trash" in str(t.get("result") or "") or any(
        isinstance(x, dict) and x.get("deleted_at") for x in t.get("duplicate_documents") or [])
