import os
import sys
import tempfile
import threading
import time

import pytest
import uvicorn

os.environ.update(PORTAL_DATA=tempfile.mkdtemp(), PORTAL_PASSWORD="uji", SECRET_KEY="x" * 32)
sys.path[:0] = [os.path.dirname(os.path.dirname(os.path.abspath(__file__))), os.path.dirname(os.path.abspath(__file__))]
import tiruan  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from app import db, folders, main  # noqa: E402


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
        for t in ("folders", "instances"):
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
    assert up("001", e.i, "foto é.jpg", b"foto")["status"] == "ok"
    assert ls(e, "001")[1] == ["foto é.jpg"] and len(ls(e, "001")[0]) == 1
    assert "001" in up("002", e.i, "foto2.jpg", b"foto")["message"]        # kembar tidak mencuri dari folder lain
    assert ls(e, "002")[1] == []
    assert not [f for f in os.listdir(db.DATA_DIR) if f.startswith("unggah-")]


def test_fitur_lama_hanya_paperless(env):
    e = env
    assert [d["name"] for d in e.c.get("/api/dashboard").json()] == ["P"]
    assert [d["name"] for d in e.c.get("/api/search", params={"q": "dok"}).json()] == ["P"]
    assert e.c.get(f"/api/instances/{e.i}/meta").status_code == 404
    t = e.c.post("/api/instances/test", json={"name": "I", "url": e.im.base, "token": "t", "kind": "immich"}).json()
    assert t["ok"] and t["version"] == "3.4.2"
