"""Klien REST API Immich. Nomor folder disimpan sebagai tag bertingkat.

Folder 001.003 -> tag "<ROOT>/001/003". Aset ditempel ke anak khusus ".../000" (nomor 000 tidak pernah
dipakai folder). Filter tag Immich selalu ikut sub-tag, jadi:
  isi folder itu saja      -> tag ".../001/003/000"
  folder beserta subfolder -> tag ".../001/003"
"""
import hashlib

import requests

from .paperless import PaperlessError

DIRECT = "000"


class Immich:
    def __init__(self, url, token, name="immich", verify_tls=True, timeout=60):
        self.base = url.rstrip("/")
        if self.base.endswith("/api"):
            self.base = self.base[:-4]
        self.name = name
        self.timeout = timeout
        self.s = requests.Session()
        self.s.verify = verify_tls
        self.s.headers.update({"x-api-key": token, "Accept": "application/json"})

    def call(self, method, path, **kw):
        kw.setdefault("timeout", self.timeout)
        r = self.s.request(method, f"{self.base}/api{path}", **kw)
        if r.status_code >= 400:
            raise PaperlessError(f"[{self.name}] {method} {path} -> {r.status_code}: {r.text[:300]}")
        return r

    def json(self, method, path, **kw):
        r = self.call(method, path, **kw)
        return r.json() if r.content else None

    def version(self):
        v = self.json("GET", "/server/version")
        return f"{v['major']}.{v['minor']}.{v['patch']}"

    def link(self, asset_id):
        return f"{self.base}/photos/{asset_id}"

    def thumb(self, asset_id):
        return self.call("GET", f"/assets/{asset_id}/thumbnail", headers={"Accept": "*/*"})

    # ------------------------------------------------------------ tag
    def tags(self):
        """{nilai lengkap: id}. Tidak di-cache: Immich menghapus tag kosong secara berkala."""
        return {t["value"]: t["id"] for t in self.json("GET", "/tags")}

    def upsert_tag(self, value):
        return next(t["id"] for t in self.json("PUT", "/tags", json={"tags": [value]}) if t["value"] == value)

    def _bulk(self, method, tag_id, asset_ids):
        bad = [r for r in self.json(method, f"/tags/{tag_id}/assets", json={"ids": list(asset_ids)}) or []
               if not r.get("success") and r.get("error") not in ("duplicate", "not_found")]
        if bad:
            raise PaperlessError(f"[{self.name}] {len(bad)} aset gagal diberi/dilepas nomor: {bad[0].get('error')}")

    def tag_assets(self, tag_id, asset_ids):
        self._bulk("PUT", tag_id, asset_ids)

    def untag_assets(self, tag_id, asset_ids):
        self._bulk("DELETE", tag_id, asset_ids)

    def asset(self, asset_id):
        return self.json("GET", f"/assets/{asset_id}")

    def find_same(self, path):
        """Aset dengan isi identik ({assetId, isTrashed}) tanpa mengunggah; None kalau belum ada / tidak didukung."""
        with open(path, "rb") as f:
            sha1 = hashlib.file_digest(f, "sha1").hexdigest()
        try:
            r = self.json("POST", "/assets/bulk-upload-check", json={"assets": [{"id": "x", "checksum": sha1}]})["results"][0]
        except PaperlessError:
            return None
        return r if r.get("action") == "reject" and r.get("reason") == "duplicate" and r.get("assetId") else None

    # ------------------------------------------------------------ cari
    def search(self, tag_ids, page=1, size=100, query=None):
        """tag_ids None = aset tanpa tag; [] = tanpa filter. query -> smart search (makna gambar)."""
        body = {"page": page, "size": size}
        if tag_ids is None or tag_ids:
            body["tagIds"] = tag_ids
        path = "/search/metadata"
        if query:
            body["query"], path = query, "/search/smart"
        a = self.json("POST", path, json=body)["assets"]
        return a["items"], bool(a.get("nextPage"))

    def iter_assets(self, tag_id, size=500):
        page = 1
        while True:
            items, more = self.search([tag_id], page, size)
            yield from items
            if not more:
                return
            page += 1
