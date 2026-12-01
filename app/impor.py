"""Impor banyak folder sekaligus dari direktori server (mount hanya-baca).

Sumber tidak pernah diubah. Aman diulang: folder bernama sama dipakai lagi, dan file yang isinya sudah ada
di Paperless/Immich tidak dikirim dua kali.
"""
import hashlib
import json
import os
import re
import shutil
import time
import unicodedata

from . import db, folders
from .folders import FolderError, MAX_DEPTH

ROOT = os.path.realpath(os.environ.get("IMPORT_DIR", "/impor"))
MEDIA = set("jpg jpeg png gif webp heic heif avif bmp tif tiff dng cr2 cr3 nef arw mp4 mov mkv avi 3gp m4v mts m2ts webm".split())
FOTO_DOK = set("jpg jpeg png gif webp bmp tif tiff heic".split())   # foto yang juga diterima Paperless
DOK = set("pdf txt csv eml doc docx xls xlsx ppt pptx odt ods odp rtf html htm".split())
SAMPAH = {"thumbs.db", "desktop.ini", "@eadir", "__macosx", "$recycle.bin", "system volume information"}
NOMOR = re.compile(r"^(?:[0-9]{3}\.)*([0-9]{3})(?:[ ._-]+(.+))?$")
ANTRE = 3                 # dokumen yang boleh diproses Paperless bersamaan, supaya OCR tidak membanjiri server
BATAS_TUNGGU = 2 * 3600
SISA_MIN = 5 * 1024 ** 3  # berhenti sebelum disk penuh


def aktif():
    return os.path.isdir(ROOT)


def _alamat(rel):
    p = os.path.realpath(os.path.join(ROOT, rel or ""))
    if p != ROOT and not p.startswith(ROOT.rstrip("/") + "/"):
        raise FolderError("Lokasi di luar folder impor")
    if not os.path.isdir(p):
        raise FolderError(f"Folder sumber tidak ada: {rel or '/'}")
    return p


def _nama(s):
    """Nama asli di disk bisa memuat byte yang bukan UTF-8; ganti supaya bisa disimpan dan ditampilkan."""
    s = s.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    return unicodedata.normalize("NFC", re.sub(r"[\x00-\x1f]", "_", s))


def _urut(s):
    return [(0, int(x), "") if x.isascii() and x.isdigit() else (1, 0, x) for x in re.split(r"([0-9]+)", _nama(s).lower())]


def _lewati(n):
    return n.startswith((".", "~$")) or n.lower() in SAMPAH


def _isi(p):
    """(subfolder, file) terurut; tautan simbolik tidak diikuti."""
    d, f = [], []
    with os.scandir(p) as it:
        for e in it:
            if _lewati(e.name) or e.is_symlink():
                continue
            if e.is_dir():
                d.append(e.name)
            elif e.is_file():
                f.append(e.name)
    return sorted(d, key=_urut), sorted(f, key=_urut)


def telusuri(rel):
    if not aktif():
        return {"aktif": False, "root": ROOT}
    p = _alamat(rel)
    try:
        d, f = _isi(p)
    except OSError as e:
        raise FolderError(f"Tidak bisa dibaca: {e.strerror}")
    path = os.path.relpath(p, ROOT)   # nama mentah, bukan _nama(): dipakai lagi sebagai alamat
    return {"aktif": True, "root": ROOT, "path": "" if path == "." else path,
            "dirs": [x for x in d if x.isprintable()], "files": len(f), "free": shutil.disk_usage(ROOT).free}


def _jenis(nama, foto_ke_dok):
    ext = nama.rpartition(".")[2].lower() if "." in nama else ""
    if ext in MEDIA and not (foto_ke_dok and ext in FOTO_DOK):
        return "media"
    if ext in DOK or ext in FOTO_DOK:
        return "dok"
    return None


def rencana(opt):
    """Hitung tanpa mengubah apa pun. opt: path, target, with_self, numbers, photos_to_docs."""
    if not aktif():
        raise FolderError(f"Folder impor {ROOT} belum dipasang (mount) di server")
    src, target = _alamat(opt["path"]), opt["target"]
    if target:
        folders.get(folders.valid(target))
        folders._ensure_not_moving(target)
    peta = folders.tree()
    anak, pakai = {}, {}                  # induk -> {nama kecil: nomor}, induk -> {nomor}
    for f in peta:
        anak.setdefault(folders.parent_of(f["code"]), {})[f["name"].lower()] = f["code"]
        pakai.setdefault(folders.parent_of(f["code"]), set()).add(f["code"])
        if f["moving_to"]:
            pakai.setdefault(folders.parent_of(f["moving_to"]), set()).add(f["moving_to"])
    names = {f["code"]: f["name"] for f in peta}
    baris, berkas, catatan, total = [], [], [], {"dok": 0, "media": 0, "lewat": 0, "kosong": 0, "bytes": 0}
    lewat_ext = {}

    def beri_nomor(induk, dirs, rel):
        """{nama dir: (nomor, baru?, nama folder)}; nomor dari nama didahulukan supaya tidak diserobot."""
        sib, used, out, ingin = anak.setdefault(induk, {}), pakai.setdefault(induk, set()), {}, {}
        for d in dirs:
            m = NOMOR.match(_nama(d)) if opt["numbers"] else None
            nama, no = _nama(d), None
            if m:
                no, nama = int(m[1]), (m[2] or _nama(d))
            ingin[d] = [no or None, nama.strip()[:120] or "tanpa nama"]
        terpakai = set()
        for d in dirs:                    # dua folder sumber tidak boleh melebur jadi satu
            nama = ingin[d][1]
            if nama.lower() in terpakai:
                nama = _nama(d).strip()[:120] or nama
            n, dasar = 2, nama[:112]
            while nama.lower() in terpakai:
                nama, n = f"{dasar} ({n})", n + 1
            terpakai.add(nama.lower())
            ingin[d][1] = nama
        kode = lambda n: f"{induk}.{n:03d}" if induk else f"{n:03d}"  # noqa: E731
        for d in dirs:
            no, nama = ingin[d]
            if nama.lower() in sib:
                c = sib[nama.lower()]
                out[d] = (c, False, names.get(c, nama))
                if no and int(c[-3:]) != no:
                    catatan.append(f"{os.path.join(rel, _nama(d))}: folder \"{nama}\" sudah ada dengan nomor {c}, nomor {no:03d} diabaikan")
        for tahap in (True, False):
            for d in dirs:
                no, nama = ingin[d]
                if d in out or bool(no) != tahap:
                    continue
                if no and kode(no) not in used:
                    c = kode(no)
                else:
                    if no:
                        catatan.append(f"{os.path.join(rel, _nama(d))}: nomor {kode(no)} sudah dipakai, diberi nomor lain")
                    c = next((kode(n) for n in range(1, 1000) if kode(n) not in used), None)
                    if not c:
                        raise FolderError(f"Nomor 001-999 di {induk or 'tingkat teratas'} habis")
                used.add(c)
                out[d] = (c, True, nama)
        return out

    def tambah(code, name, src, new):
        baris.append({"code": code, "name": name, "src": src, "new": new, "dok": 0, "media": 0, "lewat": 0})
        return baris[-1]

    def jalan(p, rel, code, b):
        try:
            dirs, files = _isi(p)
        except OSError as e:
            catatan.append(f"{rel or '/'}: tidak bisa dibaca ({e.strerror})")
            return
        n = {"dok": 0, "media": 0, "lewat": 0}
        for f in files:
            fp, frel = os.path.join(p, f), os.path.join(rel, _nama(f))
            try:
                st = os.stat(fp)
            except OSError as e:
                catatan.append(f"{frel}: tidak bisa dibaca ({e.strerror})")
                continue
            k = _jenis(f, opt["photos_to_docs"])
            if st.st_size == 0:
                total["kosong"] += 1
                k = None
            elif not k:
                ext = f.rpartition(".")[2].lower() if "." in f else "(tanpa ekstensi)"
                lewat_ext[ext] = lewat_ext.get(ext, 0) + 1
            if not code:
                catatan.append(f"{frel}: langsung di paling atas, tidak punya folder; tidak diimpor")
                k = None
            n[k or "lewat"] += 1
            if k:
                total["bytes"] += st.st_size
            berkas.append((fp, frel, code, k, st.st_size, st.st_mtime))
        for k, v in n.items():
            total[k] += v
            if b:
                b[k] += v
        if code and folders.depth(code) >= MAX_DEPTH:
            for d in dirs:
                catatan.append(f"{os.path.join(rel, _nama(d))}: lebih dari {MAX_DEPTH} tingkat, isinya masuk ke {code}")
                jalan(os.path.join(p, d), os.path.join(rel, _nama(d)), code, b)
            return
        nomor = beri_nomor(code, dirs, rel)
        for d in sorted(dirs, key=lambda x: nomor[x][0]):
            c, baru, nama = nomor[d]
            r = os.path.join(rel, _nama(d))
            jalan(os.path.join(p, d), r, c, tambah(c, nama, r, baru))

    if opt["with_self"] and src != ROOT:
        if target and folders.depth(target) >= MAX_DEPTH:
            raise FolderError(f"Folder tujuan sudah di tingkat {MAX_DEPTH}; pilih tujuan yang lebih atas")
        d = os.path.basename(src)
        c, baru, nama = beri_nomor(target, [d], "")[d]
        jalan(src, _nama(d), c, tambah(c, nama, _nama(d), baru))
    else:
        jalan(src, "", target, tambah(target, names[target], "(langsung di sumber)", False) if target else None)
    sidik = hashlib.sha256(json.dumps([opt, [(b["code"], b["name"], b["src"], b["new"]) for b in baris],
                                       [(x[1], x[2], x[3], x[4]) for x in berkas]],
                                      sort_keys=True).encode("utf-8", "replace")).hexdigest()
    return {"folders": baris, "files": berkas, "notes": catatan, "total": total, "skipped_ext": lewat_ext,
            "free": shutil.disk_usage(ROOT).free, "digest": sidik}


# ------------------------------------------------------------------ jalankan (dipanggil worker job)
def _sha(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def jalankan(ctx, params):
    r = rencana(params["opt"])
    berkas = r["files"]
    ctx.set(total=len(berkas))
    for b in r["folders"]:
        if ctx.cancelled():
            return "dibatalkan"
        if b["new"]:
            par = folders.parent_of(b["code"])
            folders.create(par, b["name"], int(b["code"][-3:]))
    ctx.log(f"{sum(b['new'] for b in r['folders'])} folder baru dibuat, {len(berkas)} file diperiksa")
    for c in r["notes"][:500]:
        ctx.log(c)
    nunggu = []     # (task, rel, code, sha, waktu)

    def hasil(rel, code, status, msg=""):
        ctx.item(None, rel, status, None, f"{code or ''} {msg}".strip())
        ctx.bump(done=1, **{{"OK": "ok", "DUPLIKAT": "dup", "TERTAHAN": "dup", "GAGAL": "fail", "DILEWATI": "skipped"}[status]: 1})

    def periksa():
        for w in list(nunggu):
            task, rel, code, _, t0 = w
            try:
                s = folders.task_status(params["doc_inst"], task)
            except Exception:  # noqa  Paperless sibuk/restart: coba lagi putaran berikutnya
                s = {"status": "proses"}
            if s["status"] == "proses" and time.time() - t0 < BATAS_TUNGGU:
                continue
            nunggu.remove(w)
            if s["status"] == "ok":
                hasil(rel, code, "OK")
            elif s["status"] in ("duplikat", "tertahan"):
                hasil(rel, code, s["status"].upper(), s["message"])
            else:
                hasil(rel, code, "GAGAL", s.get("message") or "belum selesai diproses Paperless setelah 2 jam; cek di Paperless")

    def tunggu(sampai):
        while len(nunggu) > sampai and not ctx.cancelled():
            time.sleep(JEDA)
            periksa()

    berhenti = None
    beruntun = 0
    for fp, rel, code, jenis, size, mtime in berkas:
        if ctx.cancelled():
            berhenti = "dibatalkan"
            break
        if not jenis:
            hasil(rel, code, "DILEWATI", "file kosong" if size == 0 else
                  "tidak punya folder" if not code else "jenis file tidak didukung")
            continue
        inst = params["doc_inst"] if jenis == "dok" else params["media_inst"]
        if not inst:
            hasil(rel, code, "GAGAL", f"belum ada {'Paperless' if jenis == 'dok' else 'Immich'} tujuan")
            continue
        if shutil.disk_usage(ROOT).free < SISA_MIN + size:
            ctx.log("Berhenti: ruang disk tinggal kurang dari 5 GB. Kosongkan ruang, lalu impor lagi; yang sudah masuk tidak diulang.")
            berhenti = "terhenti"
            break
        try:
            sha = None
            if jenis == "dok":
                tunggu(ANTRE - 1)
                sha = _sha(fp)
                if any(w[3] == sha for w in nunggu):   # kembarannya masih diproses
                    tunggu(0)
                if ctx.cancelled():
                    berhenti = "dibatalkan"
                    break
            s = folders.upload(code, inst, fp, _nama(os.path.basename(fp)), mtime, rel)
            beruntun = 0
        except Exception as e:  # noqa
            hasil(rel, code, "GAGAL", str(e)[:400])
            if not isinstance(e, FolderError) and "-> 400:" not in str(e):   # 400 = filenya ditolak, bukan servernya rusak
                beruntun += 1
            if beruntun >= 20:
                ctx.log("Berhenti: 20 file berturut-turut gagal. Periksa Paperless/Immich, lalu impor lagi.")
                berhenti = "terhenti"
                break
            continue
        if s["status"] == "proses":
            nunggu.append((s["task"], rel, code, sha, time.time()))
        else:
            hasil(rel, code, "OK" if s["status"] == "ok" else "DUPLIKAT", s.get("message", ""))
    tunggu(0)
    for _, rel, code, _, _ in nunggu:
        hasil(rel, code, "OK", "sudah dikirim; masih diproses Paperless saat job dibatalkan")
    return berhenti or "selesai"


JEDA = 3
