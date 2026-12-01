"""Uji duplikat terhadap Paperless SUNGGUHAN yang kosong dan sekali pakai (PAPERLESS_CONSUMER_DELETE_DUPLICATES=true).

PX_URL dan UJI_PW wajib; akun admin "uji" sudah ada. Membuat user "pemilik" dan "program".
"""
import os
import sys
import tempfile
import time

import requests

os.environ.update(PORTAL_DATA=tempfile.mkdtemp(), PORTAL_PASSWORD="uji", SECRET_KEY="x" * 32)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fastapi.testclient import TestClient  # noqa: E402
from app import main  # noqa: E402

PX, PW = os.environ["PX_URL"], os.environ["UJI_PW"]
assert PX.split("//")[1].split(":")[0] in ("127.0.0.1", "localhost"), "hanya untuk instance uji lokal"
gagal = []


def cek(nama, ok, info=""):
    print(("OK    " if ok else "GAGAL ") + nama, "" if ok else info, flush=True)
    if not ok:
        gagal.append(nama)


def j(r):
    if r.status_code >= 400:
        raise RuntimeError(f"{r.request.method} {r.request.url} {r.status_code} {r.text[:400]}")
    return r.json() if r.content else None


def token(u):
    return j(requests.post(f"{PX}/api/token/", data={"username": u, "password": PW}))["token"]


def H(t):
    return {"Authorization": f"Token {t}", "Accept": "application/json; version=9"}


adm = token("uji")
izin = [f"{a}_{m}" for m in ("document", "customfield", "tag", "paperlesstask", "uisettings") for a in ("view", "add", "change")]
uid, tok = {}, {}
for u in ("pemilik", "program"):
    uid[u] = j(requests.post(f"{PX}/api/users/", headers=H(adm), json={"username": u, "password": PW, "user_permissions": izin}))["id"]
    tok[u] = token(u)


def simpan(u, nama, data):
    """Unggah sebagai user itu; kembalikan id dokumen."""
    t = j(requests.post(f"{PX}/api/documents/post_document/", headers=H(tok[u]), files={"document": (nama, data)}))
    for _ in range(90):
        r = j(requests.get(f"{PX}/api/tasks/", headers=H(adm), params={"task_id": t}))
        r = r["results"] if isinstance(r, dict) else r
        if r and r[0]["status"] in ("SUCCESS", "FAILURE"):
            return int(r[0]["related_document"])
        time.sleep(1)


with TestClient(main.app) as c:
    c.headers["X-Portal"] = "1"
    c.post("/api/login", json={"username": "admin", "password": "uji"})
    p = j(c.post("/api/instances", json={"name": "Program", "url": PX, "token": tok["program"]}))["id"]
    A, B = [j(c.post("/api/folders", json={"parent": "", "name": n}))["code"] for n in ("A", "B")]

    def up(code, nama, data):
        r = j(c.put(f"/api/folders/{code}/upload", params={"inst": p, "filename": nama}, content=data))
        t0 = time.time()
        while r["status"] == "proses" and time.time() - t0 < 120:
            time.sleep(1)
            task = r.get("task") or task
            r = {**j(c.get("/api/folder-task", params={"inst": p, "task": task}))}
        return r

    def isi(code="", **kw):
        g = j(c.get("/api/folder-items", params={"code": code, "size": 100, **kw}))[0]
        if g.get("error"):
            raise RuntimeError(g["error"])
        return g["results"]

    d1 = simpan("pemilik", "sk-satu.txt", b"surat keputusan halal satu")
    r = requests.get(f"{PX}/api/documents/{d1}/", headers=H(tok["program"]))
    cek("dokumen pemilik tidak terbaca program", r.status_code in (403, 404), r.status_code)
    r = up(A, "salinan.txt", b"surat keputusan halal satu")
    cek("tertahan dan menyebut nomor", r["status"] == "tertahan" and f"#{d1}" in r["message"], r)
    rk = j(c.get("/api/rekap"))
    cek("masuk rekap", [x["dup"] for x in rk["rows"]] == [str(d1)] and rk["pending"] == 0, rk)
    cek("folder masih kosong", isi(A) == [])
    r = j(c.post("/api/rekap/periksa"))
    cek("periksa ulang sebelum diberi hak", r == {"resolved": 0, "left": 1, "errors": []}, r)

    def beri(doc, view, change):
        j(requests.patch(f"{PX}/api/documents/{doc}/", headers=H(tok["pemilik"]), json={"set_permissions": {
            "view": {"users": view, "groups": []}, "change": {"users": change, "groups": []}}}))
    beri(d1, [uid["program"]], [])
    r = j(c.post("/api/rekap/periksa"))
    cek("setelah hak baca: dirujuk", r == {"resolved": 1, "left": 0, "errors": []}, r)
    x = isi(A)
    cek("tampil sebagai rujukan", [(i["id"], i.get("ref")) for i in x] == [(str(d1), A)], x)
    cek("nomor tidak ditulis di dokumen orang", not j(requests.get(f"{PX}/api/documents/{d1}/", headers=H(adm)))["custom_fields"])
    time.sleep(8)
    cek("cari isi di folder menemukan rujukan", [i["id"] for i in isi(A, q="keputusan")] == [str(d1)], isi(A, q="keputusan"))
    cek("cari kata lain kosong", isi(A, q="gelatin") == [])
    cek("tidak ada di Belum dikelompokkan", str(d1) not in [i["id"] for i in isi(scope="none")])
    r = up(B, "lagi.txt", b"surat keputusan halal satu")
    cek("folder kedua juga merujuk tanpa salinan", r["status"] == "duplikat" and [i["id"] for i in isi(B)] == [str(d1)], r)

    d2 = simpan("pemilik", "sk-dua.txt", b"surat keputusan halal dua")
    beri(d2, [uid["program"]], [uid["program"]])
    r = up(B, "dua.txt", b"surat keputusan halal dua")
    x = [i for i in isi(B) if i["id"] == str(d2)]
    cek("hak ubah: nomor ditulis", r["status"] == "duplikat" and x and not x[0].get("ref") and x[0]["code"] == B, (r, x))
    r = up(A, "dua.txt", b"surat keputusan halal dua")
    cek("sudah di folder lain: dirujuk", "merujuk" in r["message"] and {i["id"] for i in isi(A)} == {str(d1), str(d2)}, r)

    d3 = simpan("pemilik", "sk-tiga.txt", b"surat keputusan halal tiga")
    j(requests.post(f"{PX}/api/documents/bulk_edit/", headers=H(adm), json={"documents": [d3], "method": "delete", "parameters": {}}))
    r = up(A, "tiga.txt", b"surat keputusan halal tiga")
    cek("kembar di sampah user lain tertahan", r["status"] == "tertahan", r)
    d4 = simpan("pemilik", "sk-empat.txt", b"surat keputusan halal empat")
    j(c.post("/api/instances", json={"name": "Pemilik", "url": PX, "token": tok["pemilik"]}))
    r = up(A, "empat.txt", b"surat keputusan halal empat")
    cek("terbaca lewat token lain: langsung dirujuk", r["status"] == "duplikat" and r["id"] == str(d4), r)
    n = j(requests.get(f"{PX}/api/documents/", headers=H(adm)))["count"]
    cek("tidak ada salinan sama sekali", n == 3, n)
    r = up(A, "baru.txt", b"benar-benar baru")
    cek("file baru tetap masuk biasa", r["status"] == "ok", r)

print("\nGAGAL:" if gagal else "\nSEMUA LULUS", gagal or "")
sys.exit(bool(gagal))
