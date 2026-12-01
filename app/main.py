"""Paperless Portal: dasbor, pencarian gabungan, cek file, task gagal, dan migrasi antar Paperless-ngx."""
import csv
import hmac
import io
import os
import re
import tempfile
import time
from contextlib import asynccontextmanager
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware

import requests

from . import db, folders, impor, jobs, pipeline
from .folders import FolderError
from .immich import Immich
from .paperless import Paperless, PaperlessError

PORTAL_USER = os.environ.get("PORTAL_USER", "admin")
PORTAL_PASSWORD = os.environ.get("PORTAL_PASSWORD", "")
SECRET_KEY = os.environ.get("SECRET_KEY", "")
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "false").lower() in ("1", "true", "yes")
STATIC = Path(__file__).parent / "static"

if not PORTAL_PASSWORD or len(SECRET_KEY) < 16:
    raise SystemExit("Set PORTAL_PASSWORD dan SECRET_KEY (min. 16 karakter) di environment.")

@asynccontextmanager
async def lifespan(_app):
    db.init()
    jobs.start()
    yield


app = FastAPI(title="Paperless Portal", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.add_middleware(SessionMiddleware, secret_key=SECRET_KEY, session_cookie="pportal",
                   max_age=12 * 3600, same_site="lax", https_only=COOKIE_SECURE)
pool = ThreadPoolExecutor(max_workers=16)


def friendly(exc):
    if isinstance(exc, requests.exceptions.SSLError):
        return "Masalah sertifikat TLS (coba matikan verifikasi TLS untuk instance ini)"
    if isinstance(exc, requests.Timeout):
        return "Timeout: Paperless terlalu lama merespons"
    if isinstance(exc, requests.ConnectionError):
        return "Tidak bisa dihubungi (mati, URL salah, atau masalah jaringan)"
    return str(exc)[:300]


@app.exception_handler(requests.RequestException)
@app.exception_handler(PaperlessError)
async def upstream_error(request: Request, exc: Exception):
    return JSONResponse({"detail": friendly(exc)}, status_code=502)


@app.exception_handler(FolderError)
async def folder_error(request: Request, exc: Exception):
    return JSONResponse({"detail": str(exc)}, status_code=400)


# ------------------------------------------------------------------ keamanan
@app.middleware("http")
async def csrf_guard(request: Request, call_next):
    # semua request yang mengubah data wajib membawa header ini (tidak bisa dikirim form lintas situs)
    if request.method in ("POST", "PUT", "DELETE", "PATCH") and request.url.path.startswith("/api/"):
        if request.headers.get("x-portal") != "1":
            return JSONResponse({"detail": "header X-Portal wajib"}, status_code=403)
    resp = await call_next(request)
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    return resp


def require_login(request: Request):
    if request.session.get("user") != PORTAL_USER:
        raise HTTPException(401, "belum login")
    return request.session["user"]


_fails = {}


class LoginIn(BaseModel):
    username: str
    password: str


@app.post("/api/login")
def login(body: LoginIn, request: Request):
    ip = request.client.host if request.client else "?"
    n, last = _fails.get(ip, (0, 0))
    if n >= 5 and time.time() - last < 300:
        raise HTTPException(429, "Terlalu banyak percobaan. Coba lagi 5 menit lagi.")
    ok = hmac.compare_digest(body.username, PORTAL_USER) & hmac.compare_digest(body.password, PORTAL_PASSWORD)
    if not ok:
        _fails[ip] = (n + 1, time.time())
        time.sleep(1)
        raise HTTPException(401, "Username atau password salah")
    _fails.pop(ip, None)
    request.session["user"] = PORTAL_USER
    return {"user": PORTAL_USER}


@app.post("/api/logout")
def logout(request: Request):
    request.session.clear()
    return {"ok": True}


@app.get("/api/me")
def me(user=Depends(require_login)):
    return {"user": user}


# ------------------------------------------------------------------ instances
class InstanceIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    url: str = Field(min_length=8)
    token: str = ""
    verify_tls: bool = True
    enabled: bool = True
    kind: str = Field("paperless", pattern="^(paperless|immich)$")


def client(iid, timeout=30) -> Paperless:
    try:
        return jobs.client_for(iid, timeout)
    except ValueError as e:
        raise HTTPException(404, str(e))


def _probe(url, token, verify_tls, name="test", kind="paperless"):
    if kind == "immich":
        im = Immich(url, token, name, verify_tls, timeout=15)
        t0 = time.time()
        version = im.version()
        im.tags()  # sekaligus menguji API key
        return {"version": version, "documents_total": None, "latency_ms": int((time.time() - t0) * 1000)}
    pl = Paperless(url, token, name, verify_tls, timeout=15)
    t0 = time.time()
    version = pl.version()
    stats = pl.statistics()
    return {"version": version, "documents_total": stats.get("documents_total"),
            "latency_ms": int((time.time() - t0) * 1000)}


@app.get("/api/instances")
def instances(_=Depends(require_login)):
    return db.list_instances()


@app.post("/api/instances/test")
def test_instance(body: InstanceIn, id: int = 0, _=Depends(require_login)):
    token = body.token
    if not token and id:
        token = db.get_instance(id, with_token=True)["token"]
    try:
        return {"ok": True, **_probe(body.url, token, body.verify_tls, kind=body.kind)}
    except Exception as e:  # noqa
        return {"ok": False, "error": friendly(e)}


@app.post("/api/instances")
def add_instance(body: InstanceIn, _=Depends(require_login)):
    if not body.token:
        raise HTTPException(400, "token wajib diisi")
    try:
        return {"id": db.save_instance(body.name, body.url, body.token, body.verify_tls, enabled=body.enabled,
                                        kind=body.kind)}
    except Exception as e:  # noqa
        raise HTTPException(400, str(e))


@app.put("/api/instances/{iid}")
def edit_instance(iid: int, body: InstanceIn, _=Depends(require_login)):
    folders.forget_fields()
    db.save_instance(body.name, body.url, body.token, body.verify_tls, iid=iid, enabled=body.enabled)
    return {"id": iid}


class EnabledIn(BaseModel):
    enabled: bool


@app.post("/api/instances/{iid}/enabled")
def toggle_instance(iid: int, body: EnabledIn, _=Depends(require_login)):
    db.set_enabled(iid, body.enabled)
    return {"id": iid, "enabled": body.enabled}


@app.delete("/api/instances/{iid}")
def del_instance(iid: int, _=Depends(require_login)):
    db.delete_instance(iid)
    return {"ok": True}


@app.get("/api/instances/{iid}/meta")
def instance_meta(iid: int, _=Depends(require_login)):
    pl = client(iid)
    tags = [{"name": t["name"], "count": t.get("document_count", 0)} for t in pl.all("/api/tags/")]
    sps = [{"name": s["name"], "count": s.get("document_count", 0), "path": s.get("path")}
           for s in pl.all("/api/storage_paths/")]
    return {"tags": sorted(tags, key=lambda x: x["name"].lower()),
            "storage_paths": sorted(sps, key=lambda x: x["name"].lower())}


# ------------------------------------------------------------------ dasbor
def _status(inst):
    out = {"id": inst["id"], "name": inst["name"], "url": inst["url"]}
    try:
        pl = client(inst["id"], timeout=15)
        t0 = time.time()
        out["version"] = pl.version()
        st = pl.statistics()
        out["latency_ms"] = int((time.time() - t0) * 1000)
        out["documents_total"] = st.get("documents_total")
        out["documents_inbox"] = st.get("documents_inbox")
        out["file_types"] = st.get("document_file_type_counts") or []
        try:
            out["failed_tasks"] = len(pl.tasks(only_failed=True))
        except Exception:  # noqa
            out["failed_tasks"] = None
        out["online"] = True
    except Exception as e:  # noqa
        out["online"] = False
        out["error"] = friendly(e)
    return out


@app.get("/api/dashboard")
def dashboard(_=Depends(require_login)):
    return list(pool.map(_status, db.active_instances()))


# ------------------------------------------------------------------ pencarian
def _search_one(inst, q, size, page=1):
    res = {"id": inst["id"], "name": inst["name"], "url": inst["url"], "results": [], "count": 0,
           "page": page, "has_more": False}
    try:
        pl = client(inst["id"], timeout=20)
        data = pl.get("/api/documents/", params={"query": q, "page_size": size, "page": page}).json()
        res["count"] = data.get("count", 0)
        res["has_more"] = bool(data.get("next")) or res["count"] > page * size
        for d in data.get("results", []):
            hit = d.get("__search_hit__") or {}
            res["results"].append({
                "id": d["id"], "title": d["title"], "created": (d.get("created") or "")[:10],
                "file": d.get("original_file_name"), "link": pl.doc_url(d["id"]),
                "highlights": hit.get("highlights") or (d.get("content") or "")[:200],
                "score": hit.get("score")})
    except Exception as e:  # noqa
        res["error"] = friendly(e)
    return res


@app.get("/api/search")
def search(q: str, instances: str = "", size: int = 20, page: int = 1, _=Depends(require_login)):
    """Pencarian full-text Paperless (sama dengan 'pencarian lanjutan' di UI Paperless):
    isi/teks OCR, judul, tag, koresponden, tipe dokumen, catatan."""
    q = q.strip()
    if not q:
        return []
    ids = {int(i) for i in instances.split(",") if i.strip().isdigit()}
    targets = [i for i in db.active_instances() if not ids or i["id"] in ids]
    size = max(1, min(size, 100))
    page = max(1, page)
    return list(pool.map(lambda i: _search_one(i, q, size, page), targets))


@app.get("/api/instances/{iid}/thumb/{doc_id}")
def thumb(iid: int, doc_id: int, _=Depends(require_login)):
    try:
        r = client(iid).thumb(doc_id)
    except Exception:  # noqa
        raise HTTPException(404)
    return Response(r.content, media_type=r.headers.get("content-type", "image/webp"),
                    headers={"Cache-Control": "private, max-age=3600"})


# ------------------------------------------------------------------ task & cek file
@app.get("/api/instances/{iid}/tasks")
def instance_tasks(iid: int, failed: bool = True, _=Depends(require_login)):
    pl = client(iid)
    out = []
    for t in pl.tasks(only_failed=failed):
        out.append({"id": t.get("id"), "file": t.get("task_file_name"), "status": t.get("status"),
                    "created": (t.get("date_created") or "")[:19].replace("T", " "),
                    "result": (t.get("result") or "")[:500], "related_document": t.get("related_document")})
    return sorted(out, key=lambda x: x["created"], reverse=True)


class AckIn(BaseModel):
    ids: list[int]


@app.post("/api/instances/{iid}/tasks/ack")
def ack_tasks(iid: int, body: AckIn, _=Depends(require_login)):
    client(iid).acknowledge_tasks(body.ids)
    return {"ok": True}


class CheckIn(BaseModel):
    names: list[str]
    instances: list[int] = []


def _check_instance(inst, names):
    out = {"id": inst["id"], "name": inst["name"], "files": {}}
    try:
        pl = client(inst["id"], timeout=30)
        trash = pl.trash()
        tmap = {}
        for d in trash or []:
            tmap.setdefault((d.get("original_file_name") or "").lower(), []).append(d)
        for n in names:
            found = []
            for d in pl.find_by_filename(n):
                found.append({"id": d["id"], "title": d["title"], "link": pl.doc_url(d["id"]),
                              "checksum": pl.checksum(d["id"])})
            out["files"][n] = {"docs": found,
                               "trash": [{"id": d["id"], "title": d["title"]} for d in tmap.get(n.lower(), [])],
                               "trash_supported": trash is not None}
    except Exception as e:  # noqa
        out["error"] = friendly(e)
    return out


@app.post("/api/checkfiles")
def checkfiles(body: CheckIn, _=Depends(require_login)):
    names = [n.strip() for n in body.names if n.strip()][:300]
    targets = [i for i in db.active_instances() if not body.instances or i["id"] in body.instances]
    per_inst = list(pool.map(lambda i: _check_instance(i, names), targets))
    rows = []
    for n in names:
        row = {"name": n, "instances": []}
        sums = set()
        for r in per_inst:
            f = r.get("files", {}).get(n, {})
            for d in f.get("docs", []):
                if d.get("checksum"):
                    sums.add(d["checksum"])
            row["instances"].append({"id": r["id"], "name": r["name"], "error": r.get("error"),
                                     "docs": f.get("docs", []), "trash": f.get("trash", [])})
        row["found_in"] = sum(1 for i in row["instances"] if i["docs"])
        row["identical"] = len(sums) <= 1
        rows.append(row)
    return rows


# ------------------------------------------------------------------ jobs
class JobIn(BaseModel):
    kind: str = Field(pattern="^(migrate|delete)$")
    src: int
    dst: int
    filter: dict
    options: dict = {}


@app.post("/api/jobs")
def create_job(body: JobIn, _=Depends(require_login)):
    if body.src == body.dst:
        raise HTTPException(400, "sumber dan tujuan tidak boleh sama")
    a, b = db.get_instance(body.src), db.get_instance(body.dst)
    if not a or not b:
        raise HTTPException(404, "instance sumber/tujuan tidak ada")
    if a["url"].rstrip("/").lower() == b["url"].rstrip("/").lower():
        raise HTTPException(400, "Sumber dan tujuan adalah Paperless yang sama (URL sama, hanya beda user). "
                                 "Migrasi di dalam satu Paperless tidak diperlukan; atur izin/pemilik dokumen di Paperless.")
    if body.kind == "delete" and not body.options.get("dry_run") and body.options.get("confirm") != "HAPUS":
        raise HTTPException(400, "konfirmasi HAPUS wajib untuk penghapusan")
    jid = jobs.submit(body.kind, body.src, body.dst, {"filter": body.filter, "options": body.options})
    return {"id": jid}


@app.get("/api/jobs")
def list_jobs(_=Depends(require_login)):
    names = {i["id"]: i["name"] for i in db.list_instances()}
    out = db.list_jobs()
    for j in out:
        j["src_name"], j["dst_name"] = names.get(j["src_instance"], "?"), names.get(j["dst_instance"], "?")
    return out


@app.get("/api/jobs/{jid}")
def get_job(jid: int, _=Depends(require_login)):
    j = db.get_job(jid)
    if not j:
        raise HTTPException(404)
    names = {i["id"]: (i["name"], i["url"]) for i in db.list_instances()}
    j["src_name"], j["src_url"] = names.get(j["src_instance"], ("?", ""))
    j["dst_name"], j["dst_url"] = names.get(j["dst_instance"], ("?", ""))
    j["resumable"] = (j["kind"] == "pipeline" and j["status"] not in ("antri", "berjalan")
                      and pipeline.ada(j["params"]["bid"]))
    return j


@app.get("/api/jobs/{jid}/items")
def job_items(jid: int, after: int = 0, status: str = "", _=Depends(require_login)):
    return db.list_items(jid, status or None, after)


@app.get("/api/jobs/{jid}/csv")
def job_csv(jid: int, _=Depends(require_login)):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["waktu", "src_id", "judul", "status", "dst_id", "pesan"])
    for it in db.all_items(jid):
        w.writerow([it["ts"], it["src_doc"] or "", it["title"] or "", it["status"], it["dst_doc"] or "", it["msg"]])
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="job-{jid}.csv"'})


@app.post("/api/jobs/{jid}/cancel")
def cancel_job(jid: int, _=Depends(require_login)):
    return {"ok": jobs.cancel(jid)}


@app.post("/api/jobs/{jid}/resume")
def resume_job(jid: int, _=Depends(require_login)):
    if not jobs.resume(jid):
        raise HTTPException(400, "Job ini tidak bisa dilanjutkan")
    return {"ok": True}


class ImportIn(BaseModel):
    src: int
    dst: int
    state: dict


@app.post("/api/import-state")
def import_state(body: ImportIn, _=Depends(require_login)):
    clean = {str(k): int(v) for k, v in body.state.items() if str(k).isdigit()}
    return {"imported": db.import_mappings(body.src, body.dst, clean)}


@app.get("/api/mappings/count")
def mapping_count(src: int, dst: int, _=Depends(require_login)):
    return {"count": db.count_mappings(src, dst)}


# ------------------------------------------------------------------ folder
class FolderIn(BaseModel):
    parent: str = ""
    name: str = Field(min_length=1, max_length=120)
    number: int | None = Field(None, ge=1, le=999)
    note: str = Field("", max_length=500)


class FolderEdit(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    note: str = Field("", max_length=500)


class MoveIn(BaseModel):
    parent: str = ""


class ItemRef(BaseModel):
    inst: int
    id: str = Field(pattern=r"^(\d+|[0-9a-fA-F-]{36})$")
    ref: str | None = None      # nomor folder tempat rujukannya, kalau yang dipilih hanya rujukan


class AssignIn(BaseModel):
    code: str | None = None
    items: list[ItemRef] = Field(max_length=1000)


def _folder_instances(ids=""):
    """Instance aktif; Paperless/Immich yang didaftarkan dua kali (URL sama) tetap tampil dua-duanya,
    karena token berbeda bisa melihat dokumen berbeda. Hasil kembar dibuang di bawah."""
    want = {int(i) for i in ids.split(",") if i.strip().isdigit()}
    return [i for i in db.active_instances(None) if not want or i["id"] in want]


@app.get("/api/folders")
def folder_tree(_=Depends(require_login)):
    return {"field": folders.FIELD, "max_depth": folders.MAX_DEPTH, "folders": folders.tree()}


@app.post("/api/folders")
def folder_create(body: FolderIn, _=Depends(require_login)):
    return folders.create(body.parent, body.name, body.number, body.note)


@app.get("/api/folder-items")
def folder_items(code: str = "", recursive: bool = False, scope: str = "folder", q: str = "", page: int = 1,
                 size: int = 50, instances: str = "", _=Depends(require_login)):
    """scope: folder (pakai code) | none (belum dikelompokkan) | all (semua file)."""
    if scope == "folder":
        folders.get(folders.valid(code))
    size, page = max(1, min(size, 100)), max(1, page)

    def one(inst):
        try:
            return folders.list_items(inst, code if scope == "folder" else None, recursive, page, size,
                                      q.strip() or None, scope == "all")
        except Exception as e:  # noqa
            return {"id": inst["id"], "name": inst["name"], "kind": inst["kind"], "results": [], "count": 0,
                    "has_more": False, "error": friendly(e)}
    insts = _folder_instances(instances)
    out = list(pool.map(one, insts))
    seen, names = set(), {f["code"]: f["name"] for f in folders.tree()}
    for inst, r in zip(insts, out):
        keep = []
        for it in r["results"]:
            key = (inst["url"].lower(), it["id"])
            if key in seen:
                continue
            seen.add(key)
            it["path"] = folders.path_name(it["code"], names) if it["code"] else None
            it["home_path"] = folders.path_name(it["home"], names) if it.get("home") else None
            keep.append(it)
        r["results"] = keep
    return out


@app.post("/api/folder-assign")
def folder_assign(body: AssignIn, _=Depends(require_login)):
    return folders.assign(body.code, [i.model_dump() for i in body.items])


@app.put("/api/folders/{code}")
def folder_edit(code: str, body: FolderEdit, _=Depends(require_login)):
    return folders.rename(code, body.name, body.note)


@app.delete("/api/folders/{code}")
def folder_delete(code: str, _=Depends(require_login)):
    folders.delete(code)
    return {"ok": True}


@app.post("/api/folders/{code}/move")
def folder_move(code: str, body: MoveIn, _=Depends(require_login)):
    return folders.move(code, body.parent)


@app.post("/api/folders/{code}/resume")
def folder_resume(code: str, _=Depends(require_login)):
    return folders.resume(code)


@app.put("/api/folders/{code}/upload")
async def folder_upload(code: str, request: Request, inst: int, filename: str, mtime: float | None = None,
                        _=Depends(require_login)):
    """Badan request = isi file mentah (tanpa multipart), ditulis bertahap ke disk lalu diteruskan."""
    from starlette.concurrency import run_in_threadpool
    name = re.sub(r"[\x00-\x1f/\\]", "_", filename).strip()[:200] or "file"
    fd, tmp = tempfile.mkstemp(dir=db.DATA_DIR, prefix="unggah-")
    try:
        with os.fdopen(fd, "wb") as f:
            async for chunk in request.stream():
                f.write(chunk)
        return await run_in_threadpool(folders.upload, code, inst, tmp, name, mtime)
    finally:
        os.unlink(tmp)


@app.get("/api/rekap")
def rekap(_=Depends(require_login)):
    return folders.list_blocked()


@app.post("/api/rekap/periksa")
def rekap_periksa(_=Depends(require_login)):
    return folders.recheck()


class RekapHapus(BaseModel):
    ids: list[int] = Field(max_length=20000)


@app.post("/api/rekap/hapus")
def rekap_hapus(body: RekapHapus, _=Depends(require_login)):
    folders.delete_blocked(body.ids)
    return {"ok": True}


@app.get("/api/rekap/csv")
def rekap_csv(_=Depends(require_login)):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["folder", "nama_folder", "file", "paperless", "kembar_dengan", "alamat", "di_sampah", "dicatat", "terakhir_diperiksa"])
    for r in folders.list_blocked()["rows"]:
        w.writerow([r["code"], r["path"], r["name"], r["inst_name"], r["dup"], r["link"], "ya" if r["trash"] else "", r["created"], r["checked"] or ""])
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": 'attachment; filename="rekap-duplikat.csv"'})


class GandaItem(ItemRef):
    codes: list[str] = Field(min_length=2, max_length=200)


class GandaKeep(BaseModel):
    items: list[GandaItem] = Field(max_length=20000)
    keep: bool = True


class GandaLepas(ItemRef):
    code: str


@app.get("/api/rekap/ganda")
def ganda(_=Depends(require_login)):
    return folders.list_multi()


@app.post("/api/rekap/ganda/keputusan")
def ganda_keep(body: GandaKeep, _=Depends(require_login)):
    folders.keep_multi([i.model_dump() for i in body.items], body.keep)
    return {"ok": True}


@app.post("/api/rekap/ganda/lepas")
def ganda_lepas(body: GandaLepas, _=Depends(require_login)):
    folders.detach(body.inst, body.id, body.code)
    return {"ok": True}


@app.get("/api/rekap/ganda/csv")
def ganda_csv(_=Depends(require_login)):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["file", "tersimpan_di", "id", "alamat", "folder", "nama_folder", "jenis", "keputusan"])
    for r in folders.list_multi()["rows"]:
        for p in r["places"]:
            w.writerow([r["title"], r["inst_name"], r["id"], r["link"], p["code"], p["path"], "nomor utama" if p["home"] else "rujukan",
                        "dibiarkan" if r["kept"] else "belum diputuskan"])
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": 'attachment; filename="file-di-beberapa-folder.csv"'})


@app.get("/api/folder-task")
def folder_task(inst: int, task: str, _=Depends(require_login)):
    return folders.task_status(inst, task)


class ProfilData(BaseModel):
    inst: int
    title: str = Field("", max_length=300)
    created: str = Field("auto", max_length=10)       # auto | file | YYYY-MM-DD
    correspondent: int | None = None
    document_type: int | None = None
    storage_path: int | None = None
    tags: list[int] = Field([], max_length=200)
    custom_fields: dict[str, str | int | float | bool | list[int] | None] = {}
    asn: bool = False
    folder: str = ""
    owner: str = Field("token", pattern=r"^(token|none|[0-9]{1,9})$")
    view_users: list[int] = []
    view_groups: list[int] = []
    change_users: list[int] = []
    change_groups: list[int] = []
    duplicate: str = Field("skip", pattern="^(skip|apply)$")


class ProfilIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    data: ProfilData


class BatchIn(BaseModel):
    profil: str = Field("", max_length=120)
    data: ProfilData


class MetaBaru(BaseModel):
    kind: str = Field(pattern="^(tags|correspondents|document_types|storage_paths)$")
    name: str = Field(min_length=1, max_length=128)
    path: str = Field("", max_length=1000)


@app.get("/api/profiles")
def profil_daftar(_=Depends(require_login)):
    return pipeline.daftar()


@app.post("/api/profiles")
def profil_baru(body: ProfilIn, _=Depends(require_login)):
    return {"id": pipeline.simpan(body.name, body.data.model_dump())}


@app.put("/api/profiles/{pid}")
def profil_ubah(pid: int, body: ProfilIn, _=Depends(require_login)):
    return {"id": pipeline.simpan(body.name, body.data.model_dump(), pid)}


@app.delete("/api/profiles/{pid}")
def profil_hapus(pid: int, _=Depends(require_login)):
    pipeline.hapus(pid)
    return {"ok": True}


@app.get("/api/pipeline/meta/{iid}")
def pipeline_meta(iid: int, _=Depends(require_login)):
    client(iid)     # 404 kalau bukan Paperless
    return pipeline.meta(iid)


@app.post("/api/pipeline/meta/{iid}")
def pipeline_meta_baru(iid: int, body: MetaBaru, _=Depends(require_login)):
    client(iid)
    return pipeline.buat_meta(iid, body.kind, body.name, body.path)


@app.post("/api/pipeline/batch")
def batch_baru(body: BatchIn, _=Depends(require_login)):
    return {"id": pipeline.batch_baru(body.profil, body.data.model_dump())}


@app.put("/api/pipeline/batch/{bid}/{n}")
async def batch_file(bid: str, n: int, request: Request, filename: str, mtime: float | None = None,
                     _=Depends(require_login)):
    if not 1 <= n <= 999999:
        raise HTTPException(400, "nomor berkas tidak sah")
    pipeline.batch(bid)
    pipeline.cek_ruang(int(request.headers.get("content-length") or 0))
    name = re.sub(r"[\x00-\x1f/\\]", "_", filename).strip()[:200] or "file"
    fd, tmp = tempfile.mkstemp(dir=pipeline.tampungan(bid), prefix="unggah-")
    try:
        with os.fdopen(fd, "wb") as f:
            async for chunk in request.stream():
                f.write(chunk)
        if not os.path.getsize(tmp):
            raise HTTPException(400, "file kosong")
        pipeline.terima(bid, n, name, mtime, tmp)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return {"ok": True}


@app.post("/api/pipeline/batch/{bid}/start")
def batch_mulai(bid: str, _=Depends(require_login)):
    b, n = pipeline.tutup(bid)
    return {"id": jobs.submit("pipeline", 0, b["data"]["inst"], {
        "bid": bid, "profil": b["profil"], "data": b["data"], "jumlah": n, "filter": {}, "options": {}})}


@app.delete("/api/pipeline/batch/{bid}")
def batch_buang(bid: str, _=Depends(require_login)):
    if os.path.exists(os.path.join(pipeline.tampungan(bid), "mulai")):
        raise HTTPException(400, "Batch sudah dijalankan")
    pipeline.buang(bid)
    return {"ok": True}


class ImporIn(BaseModel):
    path: str = Field("", max_length=2000)
    target: str = ""
    with_self: bool = True
    numbers: bool = True
    photos_to_docs: bool = False


class ImporMulai(ImporIn):
    doc_inst: int | None = None
    media_inst: int | None = None
    digest: str


def _opt(b):
    return {k: getattr(b, k) for k in ImporIn.model_fields}


@app.get("/api/impor")
def impor_lihat(path: str = "", _=Depends(require_login)):
    return impor.telusuri(path)


@app.post("/api/impor/preview")
def impor_preview(body: ImporIn, _=Depends(require_login)):
    r = impor.rencana(_opt(body))
    return {**{k: v for k, v in r.items() if k != "files"}, "folders": r["folders"][:3000], "notes": r["notes"][:500],
            "n_folders": len(r["folders"]), "n_new": sum(b["new"] for b in r["folders"]), "n_notes": len(r["notes"])}


@app.post("/api/impor")
def impor_mulai(body: ImporMulai, _=Depends(require_login)):
    for iid, kind in ((body.doc_inst, "paperless"), (body.media_inst, "immich")):
        inst = db.get_instance(iid) if iid else None
        if iid and (not inst or inst["kind"] != kind):
            raise HTTPException(400, f"tujuan {kind} tidak sah")
    if any(j["kind"] == "folder" and j["status"] in ("antri", "berjalan") for j in db.list_jobs(200)):
        raise HTTPException(409, "Masih ada impor yang berjalan; tunggu selesai atau batalkan dulu")
    r = impor.rencana(_opt(body))
    if r["digest"] != body.digest:
        raise HTTPException(409, "Isi folder sumber atau peta berubah sejak pratinjau; buat pratinjau lagi")
    if not r["total"]["dok"] + r["total"]["media"] and not any(b["new"] for b in r["folders"]):
        raise HTTPException(400, "Tidak ada yang bisa diimpor")
    if r["total"]["dok"] and not body.doc_inst:
        raise HTTPException(400, "Ada dokumen, tetapi Paperless tujuan belum dipilih")
    if r["total"]["media"] and not body.media_inst:
        raise HTTPException(400, "Ada foto/video, tetapi Immich tujuan belum dipilih")
    return {"id": jobs.submit("folder", body.doc_inst or 0, body.media_inst or 0, {
        "opt": _opt(body), "doc_inst": body.doc_inst, "media_inst": body.media_inst, "filter": {}, "options": {}})}


@app.get("/api/item-thumb/{iid}/{item_id}")
def item_thumb(iid: int, item_id: str, _=Depends(require_login)):
    try:
        ItemRef(inst=iid, id=item_id)
        r = folders.client_for(iid, 20).thumb(item_id)
    except Exception:  # noqa
        raise HTTPException(404)
    return Response(r.content, media_type=r.headers.get("content-type", "image/webp"),
                    headers={"Cache-Control": "private, max-age=3600"})


# ------------------------------------------------------------------ halaman
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/healthz")
def healthz():
    return {"ok": True}
