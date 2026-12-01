import os
import sys
import tempfile
import threading
import time

import pytest
import uvicorn

os.environ.update(PORTAL_DATA=tempfile.mkdtemp(), IMPORT_DIR=tempfile.mkdtemp(), PORTAL_PASSWORD="uji", SECRET_KEY="x" * 32)
sys.path[:0] = [os.path.dirname(os.path.dirname(os.path.abspath(__file__))), os.path.dirname(os.path.abspath(__file__))]
import tiruan  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from app import db, folders, impor, jobs, main, pipeline  # noqa: E402


def serve(app):
    s = uvicorn.Server(uvicorn.Config(app, port=0, log_level="error"))
    threading.Thread(target=s.run, daemon=True).start()
    while not s.started:
        time.sleep(0.02)
    app.state.base = f"http://127.0.0.1:{s.servers[0].sockets[0].getsockname()[1]}"
    return s


@pytest.fixture
def env():
    with db.conn() as c:
        for t in ("folders", "instances", "profiles", "refs", "blocked", "sent", "kept"):
            c.execute(f"DROP TABLE IF EXISTS {t}")
    folders.forget_fields()
    px, im = tiruan.paperless([f"dok {i}" for i in range(1, 131)]), tiruan.immich(["a.jpg", "b.mp4"])
    sp, si = serve(px), serve(im)
    with TestClient(main.app) as c:
        c.headers["X-Portal"] = "1"
        assert c.post("/api/login", json={"username": "admin", "password": "uji"}).status_code == 200
        p = c.post("/api/instances", json={"name": "P", "url": px.state.base, "token": "t"}).json()["id"]
        i = c.post("/api/instances", json={"name": "I", "url": im.state.base, "token": "t", "kind": "immich"}).json()["id"]
        yield type("E", (), dict(c=c, px=px.state, im=im.state, p=p, i=i, sp=sp, si=si))
    sp.should_exit = si.should_exit = True


def mk(e, parent, name, **kw):
    r = e.c.post("/api/folders", json={"parent": parent, "name": name, **kw})
    assert r.status_code == 200, r.text
    return r.json()["code"]


def put(e, code, docs=(), assets=()):
    r = e.c.post("/api/folder-assign", json={"code": code, "items": [{"inst": e.p, "id": str(d)} for d in docs]
                                             + [{"inst": e.i, "id": a} for a in assets]}).json()
    assert not r["errors"], r


def ls(e, code="", **kw):
    r = e.c.get("/api/folder-items", params={"code": code, "size": 100, **kw})
    assert r.status_code == 200, r.text
    out = {g["kind"]: g for g in r.json()}
    assert not any(g.get("error") for g in out.values()), out
    return sorted(i["title"] for i in out["paperless"]["results"]), sorted(i["title"] for i in out["immich"]["results"])


def codes(e):
    return {d["title"]: d["custom_fields"][0]["value"] for d in e.px.docs.values() if d["custom_fields"]}


def test_nomor_dan_kedalaman(env):
    e = env
    assert mk(e, "", "2025") == "001"
    assert mk(e, "", "2026") == "002"
    assert mk(e, "", "Arsip", number=50) == "050"
    c = "001"
    for n in range(2, 6):
        c = mk(e, c, f"t{n}")
    assert c == "001.001.001.001.001"
    assert e.c.post("/api/folders", json={"parent": c, "name": "x"}).status_code == 400
    assert e.c.post("/api/folders", json={"parent": "", "name": "arsip"}).status_code == 400      # nama kembar
    assert e.c.post("/api/folders", json={"parent": "", "name": "z", "number": 2}).status_code == 400
    for bad in ("000", "1", "001.000", "001.001.001.001.001.001", "001.", "١٢٣"):
        assert e.c.get("/api/folder-items", params={"code": bad}).status_code == 400, bad


def test_isi_langsung_dan_rekursif(env):
    e = env
    mk(e, "", "A"), mk(e, "001", "A1")
    a, b = list(e.im.assets)
    put(e, "001", [1], [a])
    put(e, "001.001", [2], [b])
    assert e.px.fields[0]["name"] == "Nomor Folder" and e.px.fields[0]["data_type"] == "string"
    assert ls(e, "001") == (["dok 1"], ["a.jpg"])
    assert ls(e, "001", recursive=True) == (["dok 1", "dok 2"], ["a.jpg", "b.mp4"])
    assert ls(e, "001.001") == (["dok 2"], ["b.mp4"])
    put(e, "001.001", [1], [a])                       # pindah: satu file satu folder
    assert ls(e, "001") == ([], [])
    put(e, None, [1], [a])                            # keluarkan
    none = ls(e, scope="none")
    assert "dok 1" in none[0] and "dok 2" not in none[0] and none[1] == ["a.jpg"]
    r = e.c.get("/api/folder-items", params={"code": "001", "recursive": True, "q": "dok"}).json()
    assert r[1]["results"][0]["path"] == "A / A1" or r[0]["results"][0]["path"] == "A / A1"


def test_pindah_folder(env):
    e = env
    mk(e, "", "A"), mk(e, "001", "A1"), mk(e, "", "B"), mk(e, "002", "B1")
    a, _ = list(e.im.assets)
    put(e, "001", range(1, 121)), put(e, "001.001", [125], [a])      # >100 menguji paginasi & batch
    r = e.c.post("/api/folders/001/move", json={"parent": "002"}).json()
    assert r == {"code": "002.002", "files": 122}
    assert codes(e)["dok 120"] == "002.002" and codes(e)["dok 125"] == "002.002.001"
    assert ls(e, "002.002.001") == (["dok 125"], ["a.jpg"])
    assert [f["code"] for f in e.c.get("/api/folders").json()["folders"]] == ["002", "002.001", "002.002", "002.002.001"]
    assert e.c.post("/api/folders/002/move", json={"parent": "002.002"}).status_code == 400


def test_pindah_terputus_lalu_dilanjutkan(env):
    e = env
    mk(e, "", "A"), mk(e, "001", "A1"), mk(e, "", "B")
    put(e, "001", [1]), put(e, "001.001", [2])
    bulk = folders._set_paperless
    n = [0]

    def putus(*a):
        n[0] += 1
        if n[0] == 2:
            raise folders.PaperlessError("putus")
        return bulk(*a)
    folders._set_paperless = putus
    try:
        assert e.c.post("/api/folders/001/move", json={"parent": "002"}).status_code == 502
    finally:
        folders._set_paperless = bulk
    assert e.c.post("/api/folder-assign", json={"code": "001", "items": [{"inst": e.p, "id": "9"}]}).status_code == 400
    assert e.c.post("/api/folders/001/resume").json()["code"] == "002.001"
    assert codes(e) == {"dok 1": "002.001", "dok 2": "002.001.001"}


def test_hapus_hanya_kosong(env):
    e = env
    mk(e, "", "A"), mk(e, "001", "A1")
    put(e, "001.001", [3])
    assert e.c.delete("/api/folders/001").status_code == 400
    assert e.c.delete("/api/folders/001.001").status_code == 400
    put(e, None, [3])
    assert e.c.delete("/api/folders/001.001").status_code == 200
    e.si.should_exit = True
    time.sleep(0.6)
    assert e.c.delete("/api/folders/001").status_code == 400      # Immich mati: tidak bisa dipastikan kosong
    r = e.c.get("/api/folder-items", params={"code": "001"}).json()
    assert any(g.get("error") for g in r if g["kind"] == "immich")


def test_unggah(env):
    e = env
    mk(e, "", "A"), mk(e, "", "B")
    up = lambda code, inst, name, data: e.c.put(f"/api/folders/{code}/upload", params={  # noqa: E731
        "inst": inst, "filename": name, "mtime": 1700000000.5}, content=data).json()
    r = up("001", e.p, 'lap "audit".pdf', b"x" * 3_000_000)
    assert r["status"] == "proses" and e.c.get("/api/folder-task", params={"inst": e.p, "task": r["task"]}).json()["status"] == "ok"
    assert e.px.docs[131]["size"] == 3_000_000
    for code, pesan in (("001", "folder ini"), ("002", "folder 001")):     # dokumen kembar tidak digandakan
        r = up(code, e.p, "kembar.pdf", b"x" * 3_000_000)
        assert r["status"] == "duplikat" and pesan in r["message"] and len(e.px.docs) == 131
    put(e, None, [131])
    assert ls(e, scope="none")[0].count("lap _audit_") == 0                 # masih dirujuk folder 002
    with db.conn() as c:
        c.execute("DELETE FROM refs")
    assert up("002", e.p, "kembar.pdf", b"x" * 3_000_000)["status"] == "duplikat" and codes(e) == {'lap _audit_': "002"}
    put(e, "001", [131])
    assert "merujuk" in up("002", e.p, "lagi.pdf", b"x" * 3_000_000)["message"]
    assert up("001", e.i, "foto é.jpg", b"foto")["status"] == "ok"
    assert ls(e, "001")[1] == ["foto é.jpg"] and len(ls(e, "001")[0]) == 1
    assert "001" in up("002", e.i, "foto2.jpg", b"foto")["message"]        # kembar dirujuk, tidak dicuri dari folder lain
    assert ls(e, "002") == (["lap _audit_"], ["foto é.jpg"]) and ls(e, "001") == (["lap _audit_"], ["foto é.jpg"])
    assert not [f for f in os.listdir(db.DATA_DIR) if f.startswith("unggah-")]


def lain(e, data=b"rahasia", token="Token t"):
    """Dokumen milik user lain yang isinya `data`, tersembunyi dari token itu."""
    import hashlib
    i = max(e.px.docs) + 1
    e.px.docs[i] = {"id": i, "title": "punya orang", "original_file_name": "o.pdf", "created": "2026-01-01", "custom_fields": [],
                    "sha256": hashlib.sha256(data).hexdigest()}
    e.px.sembunyi.setdefault(token, set()).add(i)
    e.px.tolak_kembar = True
    return i


def unggah(e, code, name, data):
    r = e.c.put(f"/api/folders/{code}/upload", params={"inst": e.p, "filename": name}, content=data).json()
    return e.c.get("/api/folder-task", params={"inst": e.p, "task": r["task"]}).json() if r["status"] == "proses" else r


def test_kembar_tak_terbaca_direkap_lalu_dirujuk(env):
    e = env
    mk(e, "", "A"), mk(e, "", "B")
    i = lain(e)
    r = unggah(e, "001", "sk.pdf", b"rahasia")
    assert r["status"] == "tertahan" and f"#{i}" in r["message"] and len(e.px.docs) == 131
    unggah(e, "001", "sk.pdf", b"rahasia")                       # diulang tidak menggandakan rekap
    rk = e.c.get("/api/rekap").json()
    assert rk["pending"] == 0 and [(x["code"], x["name"], x["dup"]) for x in rk["rows"]] == [("001", "sk.pdf", str(i))]
    assert rk["rows"][0]["link"].endswith(f"/documents/{i}/details") and "sha" not in rk["rows"][0]
    assert "sk.pdf" in e.c.get("/api/rekap/csv").text
    assert e.c.delete("/api/folders/001").status_code == 400
    assert e.c.post("/api/folders/001/move", json={"parent": "002"}).json()["code"] == "002.001"
    assert e.c.post("/api/rekap/periksa").json() == {"resolved": 0, "left": 1, "errors": []}
    e.px.sembunyi.clear()                                         # hak baca diberikan, tanpa hak ubah
    e.px.hanya_baca.add(i)
    assert e.c.post("/api/rekap/periksa").json() == {"resolved": 1, "left": 0, "errors": []}
    assert e.c.get("/api/rekap").json()["rows"] == [] and ls(e, "002.001")[0] == ["punya orang"] and codes(e) == {}
    assert ls(e, "002", recursive=True)[0] == ["punya orang"] and ls(e, "002")[0] == []
    assert "punya orang" not in ls(e, scope="none", page=2)[0]
    it = next(g for g in e.c.get("/api/folder-items", params={"code": "002.001", "q": "punya"}).json() if g["kind"] == "paperless")["results"][0]
    assert it["ref"] == "002.001" and it["path"] == "B / A" and it["home"] is None
    assert "sudah ada di folder ini" in unggah(e, "002.001", "sk.pdf", b"rahasia")["message"]
    assert e.c.delete("/api/folders/002.001").status_code == 400
    e.px.sembunyi["Token t"] = {i}                                # hak baca dicabut: tetap kelihatan sebagai rujukan putus
    it = next(g for g in e.c.get("/api/folder-items", params={"code": "002.001"}).json() if g["kind"] == "paperless")["results"][0]
    assert it["missing"] and it["title"] == "punya orang"
    for tujuan in ("002", None):                                  # rujukan dipindah lalu dikeluarkan
        r = e.c.post("/api/folder-assign", json={"code": tujuan, "items": [{"inst": e.p, "id": str(i), "ref": it["ref"]}]}).json()
        assert r == {"done": 1, "errors": []}
        it["ref"] = tujuan
    assert ls(e, "002", recursive=True)[0] == []


def test_kembar_terbaca_lewat_token_lain(env):
    """Token kedua di server yang sama boleh membaca: langsung dirujuk, tidak masuk rekap."""
    e = env
    mk(e, "", "A")
    e.c.post("/api/instances", json={"name": "P2", "url": e.px.base, "token": "t2"})
    i = lain(e)
    r = unggah(e, "001", "sk.pdf", b"rahasia")
    assert r["status"] == "duplikat" and r["id"] == str(i) and codes(e) == {"punya orang": "001"} and len(e.px.docs) == 131
    assert e.c.get("/api/rekap").json()["rows"] == []


def test_kembar_tak_terbaca_di_impor_dan_pipeline(pipa, src):
    e = pipa
    i = lain(e)
    src("PT/sk.pdf", b"rahasia"), src("PT/lain.pdf")
    j, it = impor_jalan(e)
    assert (j["ok"], j["dup"], j["fail"]) == (1, 1, 0) and it["PT/sk.pdf"][0] == "TERTAHAN"
    assert [x["name"] for x in e.c.get("/api/rekap").json()["rows"]] == ["PT/sk.pdf"]
    sk = mk(e, "", "SK")
    j = selesai(e, kirim(e, isian(e, owner="none", folder=sk), [("surat.pdf", b"rahasia")])[1])
    assert (j["ok"], j["dup"], j["fail"], j["resumable"]) == (0, 1, 0, False) and "owner" not in e.px.docs[i]
    j = selesai(e, kirim(e, isian(e), [("tanpa.pdf", b"rahasia")])[1])          # tanpa folder: cukup di log job
    assert j["dup"] == 1 and len(e.c.get("/api/rekap").json()["rows"]) == 2
    e.px.sembunyi.clear()
    e.px.hanya_baca.add(i)
    j = selesai(e, kirim(e, isian(e, owner="none", tags=[1], duplicate="apply", folder=sk), [("surat.pdf", b"rahasia")])[1])
    assert j["dup"] == 1 and "owner" not in e.px.docs[i] and not e.px.docs[i].get("tags") and ls(e, sk)[0] == ["punya orang"]
    e.c.post("/api/rekap/periksa")
    assert e.c.get("/api/rekap").json()["rows"] == []


def test_satu_file_di_beberapa_folder(env):
    e = env
    for n in "ABC":
        mk(e, "", n)
    unggah(e, "001", "x.pdf", b"sama")
    assert "merujuk" in unggah(e, "002", "y.pdf", b"sama")["message"]
    e.c.put("/api/folders/001/upload", params={"inst": e.i, "filename": "f.jpg"}, content=b"f")
    e.c.put("/api/folders/002/upload", params={"inst": e.i, "filename": "g.jpg"}, content=b"f")
    G = lambda: {r["title"]: r for r in e.c.get("/api/rekap/ganda").json()["rows"]}  # noqa: E731
    P = lambda r: [(p["code"], p["home"]) for p in r["places"]]  # noqa: E731
    g = G()
    assert P(g["x"]) == P(g["f.jpg"]) == [("001", True), ("002", False)] and not g["x"]["kept"]
    keep = lambda r, v=True: e.c.post("/api/rekap/ganda/keputusan", json={"keep": v, "items": [  # noqa: E731
        {"inst": r["inst"], "id": r["id"], "codes": [p["code"] for p in r["places"]]}]}).status_code
    assert keep(g["x"]) == 200 and G()["x"]["kept"] and not G()["f.jpg"]["kept"]
    assert e.c.post("/api/folders/002/move", json={"parent": "003"}).json()["code"] == "003.001"
    assert G()["x"]["kept"] and P(G()["x"]) == [("001", True), ("003.001", False)]      # keputusan ikut pindah
    unggah(e, "003", "z.pdf", b"sama")
    assert not G()["x"]["kept"] and len(G()["x"]["places"]) == 3                        # folder baru: putuskan lagi
    assert "dibiarkan" not in e.c.get("/api/rekap/ganda/csv").text
    lepas = lambda r, k: e.c.post("/api/rekap/ganda/lepas", json={"inst": r["inst"], "id": r["id"], "code": k}).status_code  # noqa: E731
    x, f = G()["x"], G()["f.jpg"]
    e.px.hanya_baca.add(int(x["id"]))
    assert lepas(x, "001") == 502 and len(G()["x"]["places"]) == 3                      # tak boleh diubah: tidak ada yang berubah
    e.px.hanya_baca.clear()
    assert lepas(x, "001") == 200 and codes(e)["x"] == "003" and P(G()["x"]) == [("003", True), ("003.001", False)]
    assert lepas(x, "003.001") == 200 and "x" not in G() and lepas(x, "003") == 400
    assert lepas(f, "001") == 200 and ls(e, "003.001")[1] == ["f.jpg"] and ls(e, "001") == ([], []) and G() == {}
    assert len(e.px.docs) == 131


def test_fitur_lama_hanya_paperless(env):
    e = env
    assert [d["name"] for d in e.c.get("/api/dashboard").json()] == ["P"]
    assert [d["name"] for d in e.c.get("/api/search", params={"q": "dok"}).json()] == ["P"]
    assert e.c.get(f"/api/instances/{e.i}/meta").status_code == 404
    t = e.c.post("/api/instances/test", json={"name": "I", "url": e.im.base, "token": "t", "kind": "immich"}).json()
    assert t["ok"] and t["version"] == "3.4.2"


# ------------------------------------------------------------------ impor
@pytest.fixture
def src(monkeypatch):
    monkeypatch.setattr(impor, "JEDA", 0.01)
    monkeypatch.setattr(impor, "SISA_MIN", 0)
    root = tempfile.mkdtemp()
    monkeypatch.setattr(impor, "ROOT", os.path.realpath(root))

    def tulis(rel, data=None):
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(rel.encode() if data is None else data)
    tulis.root = root
    return tulis


def prev(e, path="", **kw):
    r = e.c.post("/api/impor/preview", json={"path": path, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def impor_jalan(e, path="", **kw):
    p = prev(e, path, **kw)
    r = e.c.post("/api/impor", json={"path": path, "digest": p["digest"], "doc_inst": e.p, "media_inst": e.i, **kw})
    assert r.status_code == 200, r.text
    for _ in range(1500):
        j = e.c.get(f"/api/jobs/{r.json()['id']}").json()
        if j["status"] not in ("antri", "berjalan"):
            return j, {i["title"]: (i["status"], i["msg"]) for i in e.c.get(f"/api/jobs/{j['id']}/items").json() if i["title"]}
        time.sleep(0.02)
    raise AssertionError("macet")


def test_impor_lengkap_dan_diulang(env, src):
    e = env
    mk(e, "", "Lama", number=1)
    src("001 PT Contoh/audit.pdf"), src("001 PT Contoh/foto.jpg"), src("PT Baru/x.docx"), src("010 PT Sepuluh/y.pdf")
    src("lama/z.pdf"), src("PT Baru/.DS_Store"), src("PT Baru/arsip.zip"), src("PT Baru/kosong.pdf", b""), src("atas.pdf")
    src("PT Baru/kembar.pdf", b"sama"), src("010 PT Sepuluh/kembar2.pdf", b"sama")
    src("PT Baru/a/b/c/d/e/dalam.pdf")
    os.symlink("/etc", os.path.join(src.root, "jahat"))
    p = prev(e)
    k = {b["src"]: (b["code"], b["name"], b["new"]) for b in p["folders"]}
    assert k["lama"] == ("001", "Lama", False) and k["010 PT Sepuluh"] == ("010", "PT Sepuluh", True)
    assert k["001 PT Contoh"][1] == "PT Contoh" and k["001 PT Contoh"][0] != "001" and "jahat" not in k
    assert k["PT Baru/a/b/c/d"][0].count(".") == 4 and "PT Baru/a/b/c/d/e" not in k
    assert p["total"]["kosong"] == 1 and p["skipped_ext"] == {"zip": 1} and len(e.px.docs) == 130
    assert [f["code"] for f in e.c.get("/api/folders").json()["folders"]] == ["001"]      # pratinjau tidak mengubah
    j, it = impor_jalan(e)
    assert j["status"] == "selesai" and j["done"] == j["total"], (j, it)
    assert it["001 PT Contoh/foto.jpg"][0] == "OK" and it["PT Baru/arsip.zip"][0] == "DILEWATI"
    assert it["atas.pdf"][0] == "DILEWATI" and it["PT Baru/kosong.pdf"][0] == "DILEWATI"
    kembar = sorted([it["PT Baru/kembar.pdf"][0], it["010 PT Sepuluh/kembar2.pdf"][0]])
    assert kembar == ["DUPLIKAT", "OK"] and j["fail"] == 0
    assert codes(e)["dalam"] == k["PT Baru/a/b/c/d"][0] and codes(e)["z"] == "001"
    assert ls(e, k["001 PT Contoh"][0]) == (["audit"], ["foto.jpg"])
    n, m = len(e.px.docs), len(e.im.assets)
    p2 = prev(e)
    assert p2["n_new"] == 0
    j2, _ = impor_jalan(e)
    assert j2["ok"] == 0 and j2["dup"] == 7 + 1 - 0 and (len(e.px.docs), len(e.im.assets)) == (n, m), j2


def test_impor_tujuan_dan_batas(env, src):
    e = env
    mk(e, "", "A"), mk(e, "001", "B")
    src("X/s/1.pdf"), src("X/2.pdf")
    p = prev(e, "X", target="001")
    assert [(b["code"], b["name"]) for b in p["folders"]] == [("001.002", "X"), ("001.002.001", "s")]
    p = prev(e, "X", target="001", with_self=False)
    assert [(b["code"], b["dok"]) for b in p["folders"]] == [("001", 1), ("001.002", 1)]
    for bad in ("..", "../..", "/etc", "X/../.."):
        assert e.c.get("/api/impor", params={"path": bad}).status_code == 400, bad
    assert e.c.get("/api/impor").json()["dirs"] == ["X"]
    src("X/baru.pdf")
    r = e.c.post("/api/impor", json={"path": "X", "target": "001", "with_self": False, "digest": p["digest"], "doc_inst": e.p})
    assert r.status_code == 409
    src("X/f.jpg")
    q = prev(e, "X")
    assert e.c.post("/api/impor", json={"path": "X", "digest": q["digest"], "doc_inst": e.p}).status_code == 400
    assert prev(e, "X", photos_to_docs=True)["total"]["media"] == 0


def test_impor_nama_bentrok_dan_nfd(env, src):
    e = env
    src("001 A/1.pdf"), src("002 A/2.pdf"), src("2026 PT/3.pdf"), src("cafe\u0301/4.pdf"), src("003/5.pdf")
    j, it = impor_jalan(e)
    assert j["fail"] == 0 and j["ok"] == 5, it
    f = {x["code"]: x["name"] for x in e.c.get("/api/folders").json()["folders"]}
    assert f["001"] == "A" and f["002"] == "002 A" and f["003"] == "003"
    assert sorted(f.values()) == sorted(["A", "002 A", "003", "2026 PT", "caf\u00e9"])
    assert len(e.c.get("/api/impor").json()["dirs"]) == 5


def test_impor_berhenti_bila_server_mati(env, src):
    e = env
    for n in range(30):
        src(f"A/{n}.jpg")
    e.si.should_exit = True
    time.sleep(0.6)
    j, it = impor_jalan(e)
    assert j["status"] == "terhenti" and j["fail"] == 20


# ------------------------------------------------------------------ pipeline
@pytest.fixture
def pipa(env, monkeypatch):
    monkeypatch.setattr(pipeline, "JEDA", 0.01)
    monkeypatch.setattr(pipeline, "SISA_MIN", 0)
    env.px.fields.append({"id": 3, "name": "No SK", "data_type": "string"})
    return env


def isian(e, **kw):
    return {"inst": e.p, **kw}


def kirim(e, data, files, profil=""):
    r = e.c.post("/api/pipeline/batch", json={"profil": profil, "data": data})
    assert r.status_code == 200, r.text
    bid = r.json()["id"]
    for n, (nama, isi) in enumerate(files, 1):
        r = e.c.put(f"/api/pipeline/batch/{bid}/{n}", params={"filename": nama, "mtime": 1700000000}, content=isi)
        assert r.status_code == 200, r.text
    r = e.c.post(f"/api/pipeline/batch/{bid}/start")
    assert r.status_code == 200, r.text
    return bid, r.json()["id"]


def selesai(e, jid):
    for _ in range(1500):
        j = e.c.get(f"/api/jobs/{jid}").json()
        if j["status"] not in ("antri", "berjalan"):
            return j
        time.sleep(0.02)
    raise AssertionError("macet")


def test_profil(pipa):
    e = pipa
    pid = e.c.post("/api/profiles", json={"name": "SK MUI", "data": isian(e, tags=[1], custom_fields={"3": "x"})}).json()["id"]
    assert e.c.post("/api/profiles", json={"name": "sk mui", "data": isian(e)}).status_code == 400
    assert e.c.put(f"/api/profiles/{pid}", json={"name": "SK MUI", "data": isian(e, tags=[1, 2])}).status_code == 200
    p = e.c.get("/api/profiles").json()
    assert len(p) == 1 and p[0]["data"]["tags"] == [1, 2] and p[0]["data"]["owner"] == "token"
    assert e.c.delete(f"/api/profiles/{pid}").status_code == 200 and e.c.get("/api/profiles").json() == []
    e.px.workflows.append({"id": 9, "name": "MUI", "enabled": True, "actions": [
        {"type": 1, "assign_tags": [1], "assign_correspondent": 1, "assign_title": "SK {{ original_filename }}", "assign_owner": 1,
         "assign_view_groups": [1], "assign_custom_fields": [3], "assign_custom_fields_values": {"3": "9"}}, {"type": 3}]})
    w = e.c.get(f"/api/pipeline/meta/{e.p}").json()["workflows"][0]
    assert w["data"]["title"] == "SK {nama}" and w["data"]["custom_fields"] == {"3": "9"} and w["data"]["owner"] == "1"
    assert w["data"]["view_groups"] == [1] and len(w["notes"]) == 1
    n = e.c.post(f"/api/pipeline/meta/{e.p}", json={"kind": "tags", "name": "Batch 12"}).json()
    assert n["name"] == "Batch 12"


def test_pipeline_semua_isian(pipa):
    e = pipa
    mk(e, "", "SK")
    data = isian(e, title="SK {nama} {urut}", created="2026-05-06", correspondent=1, document_type=1, storage_path=1, tags=[1, 2],
                 custom_fields={"3": "no-{nama}"}, asn=True, folder="001", owner="none", view_groups=[1], change_users=[1])
    bid, jid = kirim(e, data, [("a.pdf", b"A"), ("b.pdf", b"B"), ("a-lagi.pdf", b"A")], "SK MUI")
    j = selesai(e, jid)
    assert (j["status"], j["ok"], j["dup"], j["fail"], j["done"]) == ("selesai", 2, 1, 0, 3), j
    d = e.px.docs[131]
    assert d["title"] == "SK a 001" and d["created"] == "2026-05-06" and d["tags"] == [1, 2]
    assert (d["correspondent"], d["document_type"], d["storage_path"]) == ("1", "1", "1")
    cf = {f["field"]: f["value"] for f in d["custom_fields"]}
    assert cf[3] == "no-a" and "001" in cf.values()
    assert [e.px.docs[i]["archive_serial_number"] for i in (131, 132)] == ["40", "41"]
    assert d["owner"] is None and d["set_permissions"] == {"view": {"users": [], "groups": [1]}, "change": {"users": [1], "groups": []}}
    assert len(e.px.docs) == 132 and not os.path.exists(pipeline.tampungan(bid)) and not j["resumable"]
    assert "owner" not in e.px.docs[1]


def test_pipeline_kembar(pipa):
    e = pipa
    selesai(e, kirim(e, isian(e), [("a.pdf", b"A")])[1])
    selesai(e, kirim(e, isian(e, tags=[1], correspondent=1), [("a.pdf", b"A")])[1])
    assert e.px.docs[131]["tags"] == [] and "correspondent" not in e.px.docs[131]
    j = selesai(e, kirim(e, isian(e, tags=[1], correspondent=1, custom_fields={"3": "z"}, duplicate="apply"), [("a.pdf", b"A")])[1])
    d = e.px.docs[131]
    assert j["dup"] == 1 and d["tags"] == [1] and d["correspondent"] == 1 and d["custom_fields"] == [{"field": 3, "value": "z"}]
    assert "owner" not in d and len(e.px.docs) == 131


def test_pipeline_gagal_lalu_diulang(pipa):
    e = pipa
    e.px.gagal_post = 2
    bid, jid = kirim(e, isian(e, tags=[2]), [(f"{n}.pdf", b"%d" % n) for n in range(4)])
    j = selesai(e, jid)
    assert (j["ok"], j["fail"], j["resumable"]) == (2, 2, True)
    assert e.c.post(f"/api/jobs/{jid}/resume").status_code == 200
    j = selesai(e, jid)
    assert (j["status"], j["ok"], j["fail"], j["done"], j["resumable"]) == ("selesai", 4, 0, 4, False), j
    assert len(e.px.docs) == 134 and e.c.post(f"/api/jobs/{jid}/resume").status_code == 400


def test_pipeline_lanjut_setelah_mati(pipa):
    """Satu berkas sudah terkirim (task tercatat) saat portal mati: tidak boleh terkirim dua kali."""
    e = pipa
    data = isian(e, owner="none")
    kirim_asli, jobs.submit = jobs.submit, lambda kind, s, t, p: db.create_job(kind, s, t, p)
    try:
        bid, jid = kirim(e, data, [("a.pdf", b"A"), ("b.pdf", b"B")])
    finally:
        jobs.submit = kirim_asli
    e.px.docs[131] = {"id": 131, "title": "a", "custom_fields": [], "original_file_name": "a.pdf"}
    f = pipeline.berkas(bid)[0]
    pipeline._catat(pipeline.tampungan(bid), 1, {**f, "task": "task-131"})
    db.init()
    assert db.get_job(jid)["status"] == "terhenti"
    assert jobs.resume(jid)
    j = selesai(e, jid)
    assert (j["ok"], j["done"]) == (2, 2) and len(e.px.docs) == 132 and e.px.docs[131]["owner"] is None


def test_pipeline_ditolak(pipa):
    e = pipa
    b = lambda **kw: e.c.post("/api/pipeline/batch", json={"data": isian(e, **kw)}).status_code  # noqa: E731
    assert b(tags=[99]) == 400 and b(correspondent=9) == 400 and b(custom_fields={"77": "x"}) == 400
    assert b(created="besok") == 400 and b(title="{salah}") == 400 and b(folder="009") == 400
    assert b(inst=e.i) == 400 and b(owner="1; x") == 422
    for x in ("..", "a" * 31, "%2e%2e"):
        assert e.c.put(f"/api/pipeline/batch/{x}/1", params={"filename": "a"}, content=b"x").status_code in (400, 404, 405)
    bid = e.c.post("/api/pipeline/batch", json={"data": isian(e)}).json()["id"]
    assert e.c.post(f"/api/pipeline/batch/{bid}/start").status_code == 400      # kosong
    assert e.c.put(f"/api/pipeline/batch/{bid}/1", params={"filename": "a"}, content=b"").status_code == 400
    assert e.c.delete(f"/api/pipeline/batch/{bid}").status_code == 200 and not pipeline.ada(bid)
