"""Uji pipeline terhadap Paperless SUNGGUHAN yang kosong dan sekali pakai. PX_URL (lokal/terowongan) dan UJI_PW wajib."""
import os
import sys
import tempfile
import time

import requests

os.environ.update(PORTAL_DATA=tempfile.mkdtemp(), PORTAL_PASSWORD="uji", SECRET_KEY="x" * 32)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fastapi.testclient import TestClient  # noqa: E402
from app import main, pipeline  # noqa: E402

pipeline.SISA_MIN = 0
PX = os.environ["PX_URL"]
assert PX.split("//")[1].split(":")[0] in ("127.0.0.1", "localhost")
s = requests.Session()
s.headers["Authorization"] = "Token " + requests.post(f"{PX}/api/token/", data={"username": "uji", "password": os.environ["UJI_PW"]}).json()["token"]
s.headers["Accept"] = "application/json; version=9"
gagal = []


def cek(nama, ok, info=""):
    print(("OK    " if ok else "GAGAL ") + nama, "" if ok else info, flush=True)
    if not ok:
        gagal.append(nama)


def baru(kind, **b):
    r = s.post(f"{PX}/api/{kind}/", json=b)
    assert r.status_code < 300, r.text
    return r.json()


u = baru("users", username="staf", password="x9!kdjfLKJ23")["id"]
g = baru("groups", name="tim", permissions=[])["id"]
cf = {t: baru("custom_fields", name=t, data_type=t)["id"] for t in ("string", "date", "integer", "boolean", "monetary", "url")}
sel = baru("custom_fields", name="pilih", data_type="select", extra_data={"select_options": [{"label": "A", "id": None}, {"label": "B", "id": None}]})
with TestClient(main.app) as c:
    c.headers["X-Portal"] = "1"
    c.post("/api/login", json={"username": "admin", "password": "uji"})
    p = c.post("/api/instances", json={"name": "P", "url": PX, "token": s.headers["Authorization"][6:]}).json()["id"]
    buat = lambda kind, n, path="": c.post(f"/api/pipeline/meta/{p}", json={"kind": kind, "name": n, "path": path})  # noqa: E731
    ids = {}
    for kind, n, path in (("tags", "SK Halal", ""), ("tags", "Batch 1", ""), ("correspondents", "MUI", ""), ("document_types", "SK", ""),
                          ("storage_paths", "sk", "{{ created_year }}/{{ correspondent }}/{{ title }}")):
        r = buat(kind, n, path)
        cek(f"buat {kind}", r.status_code == 200, r.text)
        ids[n] = r.json().get("id")
    wf = s.post(f"{PX}/api/workflows/", json={"name": "SK MUI", "order": 1, "enabled": False,
                "triggers": [{"type": 1, "sources": [1, 2, 3], "filter_filename": "*"}],
                "actions": [{"type": 1, "assign_title": "SK {{ original_filename }}", "assign_tags": [ids["SK Halal"]], "assign_correspondent": ids["MUI"],
                             "assign_owner": u, "assign_custom_fields": [cf["string"]], "assign_custom_fields_values": {str(cf["string"]): "isi"}}]})
    cek("buat workflow", wf.status_code < 300, wf.text)
    m = c.get(f"/api/pipeline/meta/{p}").json()
    w = (m.get("workflows") or [{}])[0]
    print("      workflow:", w)
    cek("baca workflow", w.get("data", {}).get("tags") == [ids["SK Halal"]] and w["data"].get("title") == "SK {nama}" and w["data"]["custom_fields"] == {str(cf["string"]): "isi"}, w)
    cek("baca user & grup", any(x["id"] == u for x in m["users"]) and any(x["id"] == g for x in m["groups"]), m["users"])
    opt = next(x for x in m["custom_fields"] if x["id"] == sel["id"])["options"]
    c.post("/api/folders", json={"parent": "", "name": "SK"})
    data = {"inst": p, "title": "SK {nama} {urut}", "created": "2026-05-06", "correspondent": ids["MUI"], "document_type": ids["SK"],
            "storage_path": ids["sk"], "tags": [ids["SK Halal"], ids["Batch 1"]], "asn": True, "folder": "001", "owner": str(u),
            "view_groups": [g], "change_users": [u],
            "custom_fields": {str(cf["string"]): "no-{nama}", str(cf["date"]): "2026-01-02", str(cf["integer"]): 5, str(cf["boolean"]): True,
                              str(cf["monetary"]): "IDR150000.00", str(cf["url"]): "https://contoh.id", str(sel["id"]): opt[1]["id"]}}

    def kirim(d, files):
        r = c.post("/api/pipeline/batch", json={"profil": "x", "data": d})
        assert r.status_code == 200, r.text
        bid = r.json()["id"]
        for n, (nama, isi) in enumerate(files, 1):
            assert c.put(f"/api/pipeline/batch/{bid}/{n}", params={"filename": nama, "mtime": 1700000000}, content=isi).status_code == 200
        jid = c.post(f"/api/pipeline/batch/{bid}/start").json()["id"]
        for _ in range(300):
            j = c.get(f"/api/jobs/{jid}").json()
            if j["status"] not in ("antri", "berjalan"):
                break
            time.sleep(1)
        it = [x for x in c.get(f"/api/jobs/{jid}/items").json() if x["title"]]
        print("      ", j["status"], [(x["title"], x["status"], x["dst_doc"], x["msg"]) for x in it])
        return j, {x["title"]: x for x in it}
    j, it = kirim(data, [("satu.txt", b"surat keputusan satu"), ("dua é.txt", b"surat keputusan dua"), ("kembar.txt", b"surat keputusan satu"), ("rusak.xyz", bytes(range(256)) * 4)])
    cek("batch", (j["ok"], j["dup"], j["fail"]) == (2, 1, 1), j)
    cek("berkas gagal bisa diulang", j["resumable"], j)
    d = s.get(f"{PX}/api/documents/{it['satu.txt']['dst_doc']}/", params={"full_perms": "true"}).json()
    print("      ", {k: d.get(k) for k in ("title", "created", "correspondent", "document_type", "storage_path", "tags", "archive_serial_number", "owner", "custom_fields", "permissions")})
    v = {f["field"]: f["value"] for f in d["custom_fields"]}
    cek("judul", d["title"] == "SK satu 001", d["title"])
    cek("tanggal", d["created"][:10] == "2026-05-06", d["created"])
    cek("koresponden/jenis/storage", (d["correspondent"], d["document_type"], d["storage_path"]) == (ids["MUI"], ids["SK"], ids["sk"]))
    cek("tag", set(d["tags"]) == {ids["SK Halal"], ids["Batch 1"]}, d["tags"])
    cek("ASN", d["archive_serial_number"] == 1, d["archive_serial_number"])
    cek("custom field", (v[cf["string"]], v[cf["date"]], v[cf["integer"]], v[cf["boolean"]], v[cf["monetary"]], v[cf["url"]], v[sel["id"]])
        == ("no-satu", "2026-01-02", 5, True, "IDR150000.00", "https://contoh.id", opt[1]["id"]), v)
    cek("nomor folder", "001" in v.values(), v)
    cek("pemilik", d["owner"] == u, d["owner"])
    cek("izin", d.get("permissions", {}).get("view", {}).get("groups") == [g] and d["permissions"]["change"]["users"] == [u], d.get("permissions"))
    j, it2 = kirim({"inst": p, "tags": [ids["Batch 1"]], "title": "Baru {nama}", "duplicate": "apply"}, [("tiga.txt", b"surat tiga")])
    j, it3 = kirim({"inst": p, "tags": [ids["SK Halal"]], "title": "Ubah {nama}", "correspondent": ids["MUI"], "owner": "none",
                    "custom_fields": {str(cf["integer"]): 9}, "duplicate": "apply"}, [("tiga.txt", b"surat tiga")])
    time.sleep(3)
    d = s.get(f"{PX}/api/documents/{it2['tiga.txt']['dst_doc']}/").json()
    cek("terapkan ke kembar", j["dup"] == 1 and d["title"] == "Ubah tiga" and d["correspondent"] == ids["MUI"] and d["owner"] is None
        and set(d["tags"]) == {ids["SK Halal"], ids["Batch 1"]} and [f["value"] for f in d["custom_fields"]] == [9], d)
    cek("tanpa pemicu workflow", s.get(f"{PX}/api/documents/", params={"page_size": 100}).json()["count"] == 3)
print("\nGAGAL:" if gagal else "\nSEMUA LULUS", gagal or "")
sys.exit(bool(gagal))
