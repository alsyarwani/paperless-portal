"""Paperless dan Immich tiruan untuk uji: hanya endpoint yang dipakai fitur folder."""
import hashlib
import json
import uuid

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response

SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10" fill="#9bc"/></svg>'


def paperless(docs=()):
    app = FastAPI()
    st = app.state
    st.docs = {i + 1: {"id": i + 1, "title": t, "original_file_name": t + ".pdf", "created": "2026-01-0%d" % (i % 9 + 1),
                       "custom_fields": []} for i, t in enumerate(docs)}
    st.fields, st.gagal_bulk = [], 0
    st.tolak_kembar, st.hanya_baca, st.sembunyi = False, set(), {}     # sembunyi: {token: {id dokumen}}

    def lihat_doc(r, i):
        return i in st.docs and i not in st.sembunyi.get(r.headers.get("authorization", ""), ())

    def match(d, q):
        if q[0] == "OR":
            return any(match(d, x) for x in q[1])
        fid, op, val = q
        have = [f["value"] for f in d["custom_fields"] if f["field"] == fid]
        if op == "exists":
            return bool(have) == val
        if op == "isnull":
            return any((h is None) == val for h in have)
        if op == "exact":
            return val in have
        if op == "istartswith":
            return any((h or "").lower().startswith(val.lower()) for h in have)
        raise HTTPException(400, op)

    @app.get("/api/statistics/")
    def stats():
        return Response('{"documents_total": %d}' % len(st.docs), media_type="application/json",
                        headers={"X-Version": "3.4.2", "X-Api-Version": "10"})

    @app.get("/api/custom_fields/")
    def cf():
        return {"results": st.fields, "next": None}

    @app.post("/api/custom_fields/")
    async def cf_new(r: Request):
        f = {"id": len(st.fields) + 7, **(await r.json())}
        st.fields.append(f)
        return f

    @app.get("/api/documents/")
    def docs_(req: Request, custom_field_query: str = "", query: str = "", page: int = 1, page_size: int = 100,
              checksum__iexact: str = "", id__in: str = ""):
        r = [d for d in st.docs.values() if lihat_doc(req, d["id"]) and (not id__in or str(d["id"]) in id__in.split(",")) and (not custom_field_query or match(d, json.loads(custom_field_query)))
             and query.lower() in d["title"].lower()
             and (not checksum__iexact or d.get("sha256") == checksum__iexact)]
        p = r[(page - 1) * page_size:page * page_size]
        more = len(r) > page * page_size
        return {"count": len(r), "results": p, "next": None if not more else
                f"{st.base}/api/documents/?page={page + 1}&page_size={page_size}&query={query}&custom_field_query="
                + __import__("urllib.parse").parse.quote(custom_field_query)}

    @app.post("/api/documents/bulk_edit/")
    async def bulk(r: Request):
        b = await r.json()
        if st.gagal_bulk:
            st.gagal_bulk -= 1
            raise HTTPException(500, "sengaja gagal")
        if st.hanya_baca & set(b["documents"]):
            raise HTTPException(403, "Insufficient permissions")
        p = b["parameters"]
        if b["method"] == "modify_tags":
            for i in b["documents"]:
                st.docs[i]["tags"] = sorted(set(st.docs[i].get("tags", [])) | set(p["add_tags"]))
            return {"result": "OK"}
        assert b["method"] == "modify_custom_fields"
        for i in b["documents"]:
            cfs = st.docs[i]["custom_fields"]
            cfs[:] = [f for f in cfs if f["field"] not in p["remove_custom_fields"]
                      and str(f["field"]) not in p["add_custom_fields"]]
            cfs += [{"field": int(k), "value": v} for k, v in p["add_custom_fields"].items()]
        return {"result": "OK"}

    @app.post("/api/documents/post_document/")
    async def post(r: Request):
        f = await r.form()
        if st.gagal_post:
            st.gagal_post -= 1
            raise HTTPException(500, "sengaja gagal")
        i = max(st.docs, default=0) + 1
        data = await f["document"].read()
        lama = next((d["id"] for d in st.docs.values() if d.get("sha256") == hashlib.sha256(data).hexdigest()), None)
        if lama and st.tolak_kembar:
            return "dup-%d" % lama
        st.docs[i] = {"id": i, "title": f["document"].filename.rsplit(".", 1)[0], "created": "2026-02-01",
                      "original_file_name": f["document"].filename, "size": len(data),
                      "sha256": hashlib.sha256(data).hexdigest(),
                      "custom_fields": [{"field": int(k), "value": v} for k, v in json.loads(f.get("custom_fields") or "{}").items()],
                      **{k: f[k] for k in ("correspondent", "document_type", "storage_path", "archive_serial_number") if k in f},
                      "tags": sorted(int(t) for t in f.getlist("tags"))}
        if "title" in f:
            st.docs[i]["title"] = f["title"]
        if "created" in f:
            st.docs[i]["created"] = f["created"]
        return "task-%d" % i

    @app.get("/api/tasks/")
    def tasks(task_id: str = ""):
        if task_id.startswith("dup-"):
            n = int(task_id[4:])
            return [{"task_id": task_id, "status": "FAILURE", "related_document": n, "duplicate_documents": [],
                     "result": f"Not consuming: It is a duplicate of document #{n}"}]
        return [{"task_id": task_id, "status": "SUCCESS", "related_document": int(task_id.split("-")[1])}]

    @app.get("/api/documents/next_asn/")
    def asn():
        return 40

    @app.patch("/api/documents/{i}/")
    async def patch(i: int, r: Request):
        st.docs[i].update(await r.json())
        return st.docs[i]

    st.meta = {"tags": ["halal", "2026"], "correspondents": ["MUI"], "document_types": ["SK Halal"],
               "storage_paths": ["sk"], "users": ["uji"], "groups": ["tim"]}
    st.workflows, st.gagal_post = [], 0
    for kind in st.meta:
        def lihat(kind=kind):
            k = "username" if kind == "users" else "name"
            return {"results": [{"id": n + 1, k: x} for n, x in enumerate(st.meta[kind])], "next": None}

        async def buat(r: Request, kind=kind):
            st.meta[kind].append((await r.json())["name"])
            return {"id": len(st.meta[kind]), "name": st.meta[kind][-1]}
        app.get(f"/api/{kind}/")(lihat)
        app.post(f"/api/{kind}/")(buat)

    @app.get("/api/workflows/")
    def wf():
        return {"results": st.workflows, "next": None}

    @app.get("/api/documents/{i}/")
    def doc(i: int, req: Request):
        if not lihat_doc(req, i):
            raise HTTPException(404, "No Document matches the given query.")
        return {**st.docs[i], "user_can_change": i not in st.hanya_baca}

    @app.get("/api/documents/{i}/thumb/")
    def thumb(i: int):
        return Response(SVG, media_type="image/svg+xml")
    return app


def immich(names=()):
    app = FastAPI()
    st = app.state
    st.assets, st.tags, st.links = {}, {}, {}   # tag id -> {aset}

    def add(name, sha=None):
        i = str(uuid.uuid4())
        st.assets[i] = {"id": i, "originalFileName": name, "type": "VIDEO" if name.endswith("mp4") else "IMAGE",
                        "localDateTime": "2026-03-04T00:00:00.000Z", "sha": sha}
        return i
    for n in names:
        add(n)

    def tagobj(t):
        return {"id": t, "value": st.tags[t], "name": st.tags[t].rsplit("/")[-1]}

    @app.get("/api/server/version")
    def ver():
        return {"major": 3, "minor": 4, "patch": 2}

    @app.get("/api/tags")
    def tags():
        return [tagobj(t) for t in st.tags]

    @app.put("/api/tags")
    async def upsert(r: Request):
        out = []
        for v in (await r.json())["tags"]:
            parts = v.split("/")
            for n in range(1, len(parts) + 1):
                val = "/".join(parts[:n])
                if val not in st.tags.values():
                    st.tags[str(uuid.uuid4())] = val
            out.append(tagobj(next(t for t, x in st.tags.items() if x == v)))
        return out

    @app.put("/api/tags/{t}/assets")
    async def put(t: str, r: Request):
        ids, out = (await r.json())["ids"], []
        for i in ids:
            dup = i in st.links.setdefault(t, set())
            st.links[t].add(i)
            out.append({"id": i, "success": not dup, **({"error": "duplicate"} if dup else {})})
        return out

    @app.delete("/api/tags/{t}/assets")
    async def rem(t: str, r: Request):
        ids = (await r.json())["ids"]
        for i in ids:
            st.links[t].discard(i)
        return [{"id": i, "success": True} for i in ids]

    @app.get("/api/assets/{i}")
    def asset(i: str):
        return {**st.assets[i], "tags": [tagobj(t) for t, l in st.links.items() if i in l]}

    @app.get("/api/assets/{i}/thumbnail")
    def thumb(i: str):
        return Response(SVG, media_type="image/svg+xml")

    @app.post("/api/assets", status_code=201)
    async def upload(r: Request):
        f = await r.form()
        assert f["fileCreatedAt"].endswith("Z")
        sha = hashlib.sha1(await f["assetData"].read()).hexdigest()
        old = next((a for a in st.assets.values() if a["sha"] == sha), None)
        if old:
            return {"id": old["id"], "status": "duplicate"}
        return {"id": add(f["filename"], sha), "status": "created"}

    async def search(r: Request):
        b = await r.json()
        items = []
        for a in st.assets.values():
            mine = [st.tags[t] for t, l in st.links.items() if a["id"] in l]
            if "tagIds" in b:
                if b["tagIds"] is None:
                    if mine:
                        continue
                elif not all(any(m == st.tags[t] or m.startswith(st.tags[t] + "/") for m in mine) for t in b["tagIds"]):
                    continue
            items.append(a)
        p, s = b["page"], b["size"]
        return {"assets": {"items": items[(p - 1) * s:p * s], "nextPage": str(p + 1) if len(items) > p * s else None}}
    app.post("/api/search/metadata")(search)
    app.post("/api/search/smart")(search)
    return app
