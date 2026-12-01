"""Profil pipeline: unggah banyak dokumen dengan metadata yang sama, pengganti workflow yang dinyalakan-matikan.

Berkas ditampung dulu di DATA_DIR/pipeline/<batch>, lalu dikirim satu per satu oleh worker. Berkas dihapus dari
tampungan begitu berhasil; yang gagal tetap di situ supaya bisa diulang, dan job yang terputus dilanjutkan sendiri.
"""
import hashlib
import json
import os
import re
import shutil
import time
import uuid
from datetime import date, datetime

from . import db, folders
from .folders import FolderError
from .paperless import PaperlessError, duplicate_of

ANTRE = 3
BATAS_TUNGGU = 2 * 3600
BATAS_BATAL = 600
SISA_MIN = 5 * 1024 ** 3
SIMPAN_HARI = 7
JEDA = 3
IZIN = ("view_users", "view_groups", "change_users", "change_groups")


def _dasar():
    return os.path.join(db.DATA_DIR, "pipeline")


def tampungan(bid):
    if not re.fullmatch(r"[0-9a-f]{32}", bid or ""):
        raise FolderError("Batch tidak sah")
    return os.path.join(_dasar(), bid)


# ------------------------------------------------------------------ metadata Paperless
def _coba(fn):
    try:
        return fn()
    except PaperlessError:      # token tidak punya izin melihat bagian ini
        return []


def meta(inst_id):
    pl = folders.client_for(inst_id, 60)
    def nama(path):  # noqa: E306
        return sorted(({"id": x["id"], "name": x.get("name") or x.get("username")} for x in pl.all(path)),
                      key=lambda x: x["name"].lower())
    cf = [{"id": x["id"], "name": x["name"], "type": x["data_type"],
           "options": [{"id": o["id"], "name": o["label"]} if isinstance(o, dict) else {"id": o, "name": o}
                       for o in (x.get("extra_data") or {}).get("select_options") or []]}
          for x in _coba(lambda: list(pl.all("/api/custom_fields/")))]
    return {"tags": _coba(lambda: nama("/api/tags/")), "correspondents": _coba(lambda: nama("/api/correspondents/")),
            "document_types": _coba(lambda: nama("/api/document_types/")),
            "storage_paths": _coba(lambda: nama("/api/storage_paths/")),
            "custom_fields": [x for x in cf if x["name"].lower() != folders.FIELD.lower()],
            "users": _coba(lambda: nama("/api/users/")), "groups": _coba(lambda: nama("/api/groups/")),
            "workflows": _coba(lambda: _workflows(pl))}


def _workflows(pl):
    out = []
    for w in pl.all("/api/workflows/"):
        d, catatan = {"tags": [], "custom_fields": {}, **{k: [] for k in IZIN}}, []
        ada = False
        for a in w.get("actions") or []:
            if a.get("type") != 1:
                catatan.append("aksi selain 'Assignment' tidak ikut disalin")
                continue
            ada = True
            for k in ("correspondent", "document_type", "storage_path"):
                if a.get("assign_" + k):
                    d[k] = a["assign_" + k]
            d["tags"] = list(dict.fromkeys(d["tags"] + (a.get("assign_tags") or [])))
            for k in IZIN:
                d[k] = list(dict.fromkeys(d[k] + (a.get("assign_" + k) or [])))
            if a.get("assign_owner"):
                d["owner"] = str(a["assign_owner"])
            vals = a.get("assign_custom_fields_values") or {}
            for f in a.get("assign_custom_fields") or []:
                d["custom_fields"][str(f)] = vals.get(str(f))
            if a.get("assign_title"):
                t = re.sub(r"\{\{?\s*original_filename\s*\}?\}", "{nama}", a["assign_title"])
                if re.search(r"\{(?!nama\})|\{%", t):
                    catatan.append(f"judul memakai variabel yang tidak didukung: {a['assign_title']}")
                else:
                    d["title"] = t
        if ada:
            out.append({"id": w["id"], "name": w["name"], "enabled": bool(w.get("enabled")), "data": d,
                        "notes": list(dict.fromkeys(catatan))})
    return out


def buat_meta(inst_id, kind, name, path=""):
    pl = folders.client_for(inst_id, 60)
    body = {"name": name.strip(), "matching_algorithm": 0}
    if kind == "storage_paths":
        body["path"] = path.strip()
    x = pl.post(f"/api/{kind}/", json=body).json()
    return {"id": x["id"], "name": x["name"]}


# ------------------------------------------------------------------ profil
def daftar():
    with db.conn() as c:
        rows = [dict(r) for r in c.execute("SELECT id, name, data FROM profiles ORDER BY name COLLATE NOCASE")]
    for r in rows:
        r["data"] = json.loads(r["data"])
    return rows


def simpan(name, data, pid=None):
    name = name.strip()
    if not name:
        raise FolderError("Nama profil wajib diisi")
    with db.conn() as c:
        r = c.execute("SELECT id FROM profiles WHERE name=? COLLATE NOCASE", (name,)).fetchone()
        if r and r["id"] != pid:
            raise FolderError(f"Sudah ada profil bernama \"{name}\"")
        if pid:
            if not c.execute("UPDATE profiles SET name=?, data=? WHERE id=?", (name, json.dumps(data), pid)).rowcount:
                raise FolderError("Profil tidak ada")
            return pid
        return c.execute("INSERT INTO profiles(name,data,created) VALUES(?,?,?)",
                         (name, json.dumps(data), db.now())).lastrowid


def hapus(pid):
    with db.conn() as c:
        c.execute("DELETE FROM profiles WHERE id=?", (pid,))


def periksa(data):
    """Tolak di awal kalau isian merujuk sesuatu yang sudah tidak ada, daripada semua berkas gagal satu-satu."""
    inst = db.get_instance(data["inst"])
    if not inst or inst["kind"] != "paperless":
        raise FolderError("Paperless tujuan belum dipilih atau sudah dihapus")
    if data["folder"]:
        folders.get(folders.valid(data["folder"]))
        folders._ensure_not_moving(data["folder"])
    if data["created"] not in ("auto", "file"):
        try:
            date.fromisoformat(data["created"])
        except ValueError:
            raise FolderError("Tanggal dokumen tidak sah")
    _isi_templat(data["title"], "x", 1)
    m = meta(data["inst"])
    hilang = []
    for k, sumber in (("correspondent", "correspondents"), ("document_type", "document_types"), ("storage_path", "storage_paths")):
        if data[k] and data[k] not in {x["id"] for x in m[sumber]}:
            hilang.append(k)
    if set(data["tags"]) - {x["id"] for x in m["tags"]}:
        hilang.append("tag")
    if {int(k) for k in data["custom_fields"]} - {x["id"] for x in m["custom_fields"]}:
        hilang.append("custom field")
    if hilang:
        raise FolderError("Sudah tidak ada atau tidak terlihat di Paperless: " + ", ".join(hilang) + ". Perbaiki isian dulu.")


# ------------------------------------------------------------------ tampungan
def batch_baru(profil, data):
    periksa(data)
    bid = uuid.uuid4().hex
    os.makedirs(tampungan(bid))
    with open(os.path.join(tampungan(bid), "batch.json"), "w") as f:
        json.dump({"profil": profil, "data": data}, f)
    return bid


def batch(bid):
    try:
        with open(os.path.join(tampungan(bid), "batch.json")) as f:
            return json.load(f)
    except FileNotFoundError:
        raise FolderError("Batch tidak ada atau sudah selesai")


def ada(bid):
    return os.path.isfile(os.path.join(tampungan(bid), "batch.json"))


def cek_ruang(size):
    if shutil.disk_usage(db.DATA_DIR).free < SISA_MIN + size:
        raise FolderError("Ruang disk portal tinggal kurang dari 5 GB")


def _catat(d, n, isi):
    p = os.path.join(d, f"{n:06d}.json")
    with open(p + ".tmp", "w") as f:
        json.dump(isi, f)
    os.replace(p + ".tmp", p)


def terima(bid, n, name, mtime, tmp):
    d = tampungan(bid)
    if not ada(bid) or os.path.exists(os.path.join(d, "mulai")):
        raise FolderError("Batch sudah ditutup")
    os.replace(tmp, os.path.join(d, f"{n:06d}.bin"))
    _catat(d, n, {"n": n, "name": name, "mtime": mtime})


def berkas(bid):
    d, out = tampungan(bid), []
    for p in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if re.fullmatch(r"[0-9]{6}\.json", p):
            with open(os.path.join(d, p)) as f:
                out.append(json.load(f))
    return out


def tutup(bid):
    """Tandai unggahan selesai; return jumlah berkas."""
    b, n = batch(bid), len(berkas(bid))
    if not n:
        raise FolderError("Belum ada berkas di batch ini")
    try:
        os.close(os.open(os.path.join(tampungan(bid), "mulai"), os.O_CREAT | os.O_EXCL))
    except FileExistsError:
        raise FolderError("Batch sudah dijalankan")
    return b, n


def buang(bid):
    shutil.rmtree(tampungan(bid), ignore_errors=True)


def bersihkan():
    if not os.path.isdir(_dasar()):
        return
    for b in os.listdir(_dasar()):
        p = os.path.join(_dasar(), b)
        if os.path.getmtime(p) < time.time() - SIMPAN_HARI * 86400:
            shutil.rmtree(p, ignore_errors=True)


# ------------------------------------------------------------------ kirim
def _isi_templat(t, nama, n):
    def ganti(m):
        k = m[1]
        if k == "nama":
            return nama
        if k == "urut":
            return f"{n:03d}"
        if k == "tanggal":
            return date.today().isoformat()
        raise FolderError(f"Variabel {{{k}}} tidak dikenal; pakai {{nama}}, {{urut}}, atau {{tanggal}}")
    return re.sub(r"\{([^{}]*)\}", ganti, t or "")


def _cf(data, nama, n):
    out = {}
    for k, v in data["custom_fields"].items():
        if isinstance(v, str) and "{" in v:
            v = _isi_templat(v, nama, n)
        out[str(k)] = v
    return out


def _form(data, f, asn, fid):
    """Pasangan (kolom, nilai); tag berulang, jadi bukan dict."""
    nama = os.path.splitext(f["name"])[0]
    out = []
    t = _isi_templat(data["title"], nama, f["n"]).strip()[:128]
    if t:
        out.append(("title", t))
    if data["created"] == "file":
        if f.get("mtime"):
            out.append(("created", datetime.fromtimestamp(f["mtime"]).date().isoformat()))
    elif data["created"] != "auto":
        out.append(("created", data["created"]))
    for k in ("correspondent", "document_type", "storage_path"):
        if data[k]:
            out.append((k, data[k]))
    out += [("tags", t) for t in data["tags"]]
    if asn:
        out.append(("archive_serial_number", asn))
    cf = _cf(data, nama, f["n"])
    if fid:
        cf[str(fid)] = data["folder"]
    if cf:
        out.append(("custom_fields", json.dumps(cf)))
    return out


def _izin(data):
    """Pemilik dan izin tidak bisa dititipkan saat unggah; dipasang setelah dokumen jadi."""
    p = {}
    if data["owner"] == "none":
        p["owner"] = None
    elif data["owner"].isdigit():
        p["owner"] = int(data["owner"])
    if any(data[k] for k in IZIN):
        p["set_permissions"] = {a: {"users": data[a + "_users"], "groups": data[a + "_groups"]} for a in ("view", "change")}
    return p


def _terapkan(pl, doc, data, f, fid):
    """Pasang isian profil ke dokumen yang sudah ada (pilihan untuk berkas kembar)."""
    form = dict(x for x in _form({**data, "tags": [], "custom_fields": {}}, f, None, None))
    if data["tags"]:
        pl.bulk_edit([doc], "modify_tags", {"add_tags": data["tags"], "remove_tags": []})
    cf = _cf(data, os.path.splitext(f["name"])[0], f["n"])
    if fid:
        cf[str(fid)] = data["folder"]
    if cf:
        pl.bulk_edit([doc], "modify_custom_fields", {"add_custom_fields": cf, "remove_custom_fields": []})
    form.update(_izin(data))
    if form:
        pl.patch(f"/api/documents/{doc}/", json=form)


def _tugas(pl, task):
    """(status, id dokumen, pesan); status kembar: ditolak karena sama dengan dokumen itu"""
    res = pl.get("/api/tasks/", params={"task_id": task}).json()
    res = res.get("results", []) if isinstance(res, dict) else res
    t = next((x for x in res if x.get("task_id") == task), None) or {}
    st = (t.get("status") or "PENDING").upper()
    dup = duplicate_of(t.get("result")) if st in ("SUCCESS", "FAILURE") else None
    if dup:
        return "kembar", dup, "sampah" if folders.in_trash(t) else ""
    if st == "SUCCESS":
        ids = t.get("related_document_ids") or [t.get("related_document")]
        doc = int(ids[0]) if ids[0] else None
        # Paperless bisa menandai SUCCESS untuk berkas kembar yang tidak jadi disimpan
        return ("ok" if doc else "gagal"), doc, str(t.get("result") or "")[:300]
    if st in ("FAILURE", "REVOKED"):
        return "gagal", None, str(t.get("result") or st)[:300]
    return "proses", None, ""


def jalankan(ctx, params):
    data, bid = params["data"], params["bid"]
    d = tampungan(bid)
    pl = folders.client_for(data["inst"], 600)
    fid = folders.field_id(pl, create_missing=True) if data["folder"] else None
    izin = _izin(data)
    sisa = berkas(bid)
    ctx.set(total=params["jumlah"], done=params["jumlah"] - len(sisa), fail=0)
    asn = int(pl.get("/api/documents/next_asn/").json()) if data["asn"] else None
    asn = max([asn or 0] + [f["asn"] + 1 for f in sisa if f.get("asn")]) if data["asn"] else None
    nunggu = []          # {f, task, sha, t0}
    K = {"OK": "ok", "DUPLIKAT": "dup", "TERTAHAN": "dup", "GAGAL": "fail"}

    def hasil(f, status, doc=None, msg=""):
        ctx.item(None, f["name"], status, doc, msg)
        ctx.bump(done=1, **{K[status]: 1})
        if status == "GAGAL":     # disimpan untuk "Ulangi yang gagal"
            _catat(d, f["n"], {k: f[k] for k in ("n", "name", "mtime")})
            return
        for x in ("bin", "json"):
            try:
                os.unlink(os.path.join(d, f"{f['n']:06d}.{x}"))
            except FileNotFoundError:
                pass

    def selesai(f, doc):
        if izin:
            try:
                pl.patch(f"/api/documents/{doc}/", json=izin)
            except Exception as e:  # noqa
                return hasil(f, "OK", doc, f"masuk, tetapi pemilik/izin gagal dipasang: {str(e)[:250]}")
        hasil(f, "OK", doc)

    def kembar(f, hit):
        """Dokumen yang sama sudah ada dan terbaca: terapkan isian (kalau diminta dan boleh), atau cukup rujuk di folder."""
        iid, cl, d0 = hit
        if data["duplicate"] == "apply" and iid == data["inst"] and d0.get("user_can_change", True):
            _terapkan(pl, d0["id"], data, f, fid)
            return hasil(f, "DUPLIKAT", d0["id"], "sudah ada; isian profil diterapkan ke dokumen itu")
        msg = "sudah ada di Paperless, tidak diubah"
        if data["duplicate"] == "apply":
            msg = "sudah ada, tetapi program tidak punya hak ubah; isian tidak diterapkan"
        if data["folder"]:
            msg += "; folder " + data["folder"] + ": " + folders.place(data["folder"], iid, cl, d0)["message"]
        hasil(f, "DUPLIKAT", d0["id"], msg)

    def ditolak(f, dup, sampah):
        sums = folders._sums(os.path.join(d, f"{f['n']:06d}.bin"))
        hit = folders.find_same(data["inst"], sums, dup)
        if hit:
            return kembar(f, hit)
        msg = f"kembar dengan dokumen #{dup} yang " + ("ada di sampah" if sampah else "tidak bisa dibaca program")
        if data["folder"]:
            msg = folders.settle(data["folder"], data["inst"], sums, f["name"], dup, sampah)["message"]
        hasil(f, "TERTAHAN", None, msg)

    def putaran():
        for w in list(nunggu):
            try:
                st, doc, msg = _tugas(pl, w["task"])
            except Exception:  # noqa
                st, doc, msg = "proses", None, ""
            if st == "proses":
                if time.time() - w["t0"] < BATAS_TUNGGU:
                    continue
                msg = "belum selesai diproses Paperless setelah 2 jam"
            nunggu.remove(w)
            if st == "kembar":
                try:
                    ditolak(w["f"], doc, bool(msg))
                except Exception as e:  # noqa
                    hasil(w["f"], "GAGAL", None, f"kembar dengan dokumen #{doc}; {str(e)[:300]}")
            elif st == "ok":
                selesai(w["f"], doc)
            else:
                hasil(w["f"], "GAGAL", None, msg or "gagal diproses Paperless")

    def tunggu(sampai, batas=None):
        t0 = time.time()
        while len(nunggu) > sampai and (batas is None or time.time() - t0 < batas):
            if batas is None and ctx.cancelled():
                return
            time.sleep(JEDA)
            putaran()

    akhir, beruntun = None, 0
    for f in sisa:
        if ctx.cancelled():
            akhir = "dibatalkan"
            break
        path = os.path.join(d, f"{f['n']:06d}.bin")
        try:
            if f.get("task"):     # sudah terkirim sebelum portal terhenti
                nunggu.append({"f": f, "task": f["task"], "sha": None, "t0": time.time()})
                continue
            tunggu(ANTRE - 1)
            if ctx.cancelled():
                akhir = "dibatalkan"
                break
            with open(path, "rb") as h:
                sha = hashlib.file_digest(h, "sha256").hexdigest()
            if any(w["sha"] == sha for w in nunggu):
                tunggu(0)
            hit = folders.find_same(data["inst"], folders._sums(path))
            if hit:
                kembar(f, hit)
                beruntun = 0
                continue
            if data["asn"] and not f.get("asn"):
                f["asn"], asn = asn, asn + 1
            body = folders._Multipart(_form(data, f, f.get("asn"), fid), f["name"], path, "document")
            try:
                f["task"] = pl.post("/api/documents/post_document/", data=body, timeout=600,
                                    headers={"Content-Type": body.content_type}).json()
            finally:
                body.close()
            _catat(d, f["n"], f)
            nunggu.append({"f": f, "task": f["task"], "sha": sha, "t0": time.time()})
            beruntun = 0
        except Exception as e:  # noqa
            hasil(f, "GAGAL", None, str(e)[:400])
            if "-> 400:" not in str(e):
                beruntun += 1
            if beruntun >= 10:
                ctx.log("Berhenti: 10 berkas berturut-turut gagal. Periksa Paperless, lalu klik Ulangi yang belum masuk.")
                akhir = "terhenti"
                break
    if akhir == "dibatalkan" or ctx.cancelled():
        akhir = "dibatalkan"
        tunggu(0, BATAS_BATAL)
        ctx.log("Dibatalkan; berkas yang belum dikirim tetap disimpan 7 hari dan bisa dilanjutkan.")
    else:
        tunggu(0)
        if ctx.cancelled():
            akhir = "dibatalkan"
            tunggu(0, BATAS_BATAL)
    if not berkas(bid):
        buang(bid)
    return akhir or "selesai"
