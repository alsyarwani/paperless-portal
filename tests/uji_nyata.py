"""Uji terhadap Paperless + Immich SUNGGUHAN yang kosong dan sekali pakai (jangan arahkan ke data asli).

PX_URL, IM_URL, UJI_PW wajib; akun Paperless "uji" sudah ada, Immich belum punya akun admin.
"""
import io
import os
import sys
import tempfile
import time

import requests
from PIL import Image

os.environ.update(PORTAL_DATA=tempfile.mkdtemp(), PORTAL_PASSWORD="uji", SECRET_KEY="x" * 32)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fastapi.testclient import TestClient  # noqa: E402
from app import main  # noqa: E402

PX, IM, PW = os.environ["PX_URL"], os.environ["IM_URL"], os.environ["UJI_PW"]
for u in (PX, IM):
    assert u.split("//")[1].split(":")[0] in ("127.0.0.1", "localhost"), "hanya untuk instance uji lokal"
IZIN = ["asset.read", "asset.view", "asset.upload", "tag.read", "tag.create", "tag.asset"]
gagal = []


def cek(nama, ok, info=""):
    print(("OK    " if ok else "GAGAL ") + nama, "" if ok else info, flush=True)
    if not ok:
        gagal.append(nama)


def j(r):
    if r.status_code >= 400:
        raise RuntimeError(f"{r.request.method} {r.request.url} {r.status_code} {r.text[:400]}")
    return r.json() if r.content else None


ptok = j(requests.post(f"{PX}/api/token/", data={"username": "uji", "password": PW}))["token"]
requests.post(f"{IM}/api/auth/admin-sign-up", json={"email": "uji@example.test", "password": PW, "name": "uji"})
itok = j(requests.post(f"{IM}/api/auth/login", json={"email": "uji@example.test", "password": PW}))["accessToken"]
kunci = j(requests.post(f"{IM}/api/api-keys", headers={"Authorization": f"Bearer {itok}"},
                        json={"name": "portal", "permissions": IZIN}))["secret"]


def jpg(warna):
    b = io.BytesIO()
    Image.new("RGB", (320, 240), warna).save(b, "JPEG")
    return b.getvalue()


with TestClient(main.app) as c:
    c.headers["X-Portal"] = "1"
    c.post("/api/login", json={"username": "admin", "password": "uji"})
    for k, u, t in (("paperless", PX, ptok), ("immich", IM, kunci)):
        r = j(c.post("/api/instances/test", json={"name": k, "url": u, "token": t, "kind": k}))
        cek(f"tes koneksi {k} {r.get('version')}", r.get("ok"), r)
    p = j(c.post("/api/instances", json={"name": "P", "url": PX, "token": ptok}))["id"]
    i = j(c.post("/api/instances", json={"name": "I", "url": IM, "token": kunci, "kind": "immich"}))["id"]
    mk = lambda par, n: j(c.post("/api/folders", json={"parent": par, "name": n}))["code"]  # noqa: E731
    A, A1, B = mk("", "2026"), mk("001", "PT Contoh"), mk("", "Arsip")
    dalam = A1
    for n in range(3):
        dalam = mk(dalam, f"t{n}")

    def up(code, inst, nama, data):
        r = j(c.put(f"/api/folders/{code}/upload", params={"inst": inst, "filename": nama, "mtime": 1700000000.5},
                    content=data))
        t0 = time.time()
        while r.get("status") == "proses" and time.time() - t0 < 180:
            time.sleep(2)
            s = j(c.get("/api/folder-task", params={"inst": inst, "task": r["task"]}))
            if s["status"] != "proses":
                r = s
        return r

    def ls(code="", **kw):
        out = {g["kind"]: g for g in j(c.get("/api/folder-items", params={"code": code, "size": 100, **kw}))}
        for g in out.values():
            if g.get("error"):
                raise RuntimeError(g["error"])
        return {k: sorted(x["title"] for x in g["results"]) for k, g in out.items()}, out

    def sama(nama, code, px, im, **kw):
        try:
            d = ls(code, **kw)[0]
            cek(nama, d == {"paperless": px, "immich": im}, d)
        except Exception as e:  # noqa
            cek(nama, False, e)

    cek("unggah dokumen", up(A, p, "alfa.txt", b"laporan audit bahan gelatin")["status"] == "ok")
    r = up(A1, p, 'beta "é".txt', "daftar pemasok daging".encode())
    cek("unggah nama aneh", r["status"] == "ok", r)
    r = up(dalam, p, "gama.txt", b"sertifikat kedalaman lima")
    cek("unggah kedalaman 5", r["status"] == "ok", r)
    r = up(A, p, "alfa-kembar.txt", b"laporan audit bahan gelatin")
    cek("dokumen kembar tidak digandakan", r["status"] == "duplikat" and "folder ini" in r["message"], r)
    r = up(B, p, "alfa-kembar.txt", b"laporan audit bahan gelatin")
    cek("dokumen kembar tidak dicuri", r["status"] == "duplikat" and "001" in r["message"], r)
    cek("unggah foto", up(A, i, "satu.jpg", jpg("red"))["status"] == "ok")
    cek("unggah foto subfolder", up(A1, i, "dua é.jpg", jpg("blue"))["status"] == "ok")
    r = up(B, i, "satu-lagi.jpg", jpg("red"))
    cek("foto kembar tidak dicuri", r["status"] == "duplikat" and "001" in r["message"], r)
    time.sleep(8)
    print("      judul:", ls(A, recursive=True)[0])
    T = ls(A1)[0]["paperless"]
    sama("isi langsung", A, ["alfa"], ["satu.jpg"])
    sama("isi subfolder", A1, T, ["dua é.jpg"])
    cek("satu dokumen di subfolder", len(T) == 1, T)
    sama("rekursif", A, sorted(["alfa", "gama"] + T), ["dua é.jpg", "satu.jpg"], recursive=True)
    sama("folder kosong", B, [], [])
    for q in ("gelatin", "nomor:x"):
        g = {x["kind"]: x for x in j(c.get("/api/folder-items", params={"scope": "all", "q": q}))}
        print("      cari", q, [(x["title"], x["path"]) for x in g["paperless"]["results"]], g["paperless"].get("error"),
              "| immich:", g["immich"].get("error") or len(g["immich"]["results"]))
        if q == "gelatin":
            cek("cari isi dokumen", [x["title"] for x in g["paperless"]["results"]] == ["alfa"])
    g = {x["kind"]: x for x in j(c.get("/api/folder-items", params={"code": B, "q": "gelatin"}))}
    cek("cari dibatasi folder", g["paperless"]["results"] == [] and not g["paperless"].get("error"), g["paperless"])
    items = ls(A)[1]
    for k, inst in (("paperless", p), ("immich", i)):
        x = items[k]["results"][0]
        r = c.get(f"/api/item-thumb/{inst}/{x['id']}")
        cek(f"gambar kecil {k}", r.status_code == 200 and len(r.content) > 100, r.status_code)
        r = j(c.post("/api/folder-assign", json={"code": B, "items": [{"inst": inst, "id": x["id"]}]}))
        cek(f"pindah file {k}", not r["errors"], r)
    sama("asal kosong", A, [], [])
    sama("tujuan terisi", B, ["alfa"], ["satu.jpg"])
    for k, inst in (("paperless", p), ("immich", i)):
        r = j(c.post("/api/folder-assign", json={"code": None, "items": [{"inst": inst, "id": items[k]["results"][0]["id"]}]}))
        cek(f"keluarkan {k}", not r["errors"], r)
    sama("belum dikelompokkan", "", ["alfa"], ["satu.jpg"], scope="none")
    sama("folder jadi kosong", B, [], [])
    r = c.post(f"/api/folders/{A1}/move", json={"parent": ""})
    cek("pindah folder", r.status_code == 200 and r.json()["files"] == 3, r.text)
    if r.status_code == 200:
        N = r.json()["code"]
        sama("isi ikut pindah", N, sorted(["gama"] + T), ["dua é.jpg"], recursive=True)
        sama("asal bersih", A, [], [], recursive=True)
        cek("hapus folder berisi ditolak", c.delete(f"/api/folders/{N}.001.001.001").status_code == 400)
    cek("hapus folder kosong", c.delete(f"/api/folders/{B}").status_code == 200)
    sama("semua file", "", sorted(["alfa", "gama"] + T), ["dua é.jpg", "satu.jpg"], scope="all")

print("\nGAGAL:" if gagal else "\nSEMUA LULUS", gagal or "")
sys.exit(bool(gagal))
