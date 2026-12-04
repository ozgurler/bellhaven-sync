"""Thin client for the CRM sandbox API (stdlib only)."""
import json
import os
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ.get("CRM_BASE", "https://analyst-assessment-production.up.railway.app/api/v1")


class CRM:
    def __init__(self, token=None):
        self.token = token or os.environ["CRM_TOKEN"]

    def _req(self, method, path, params=None, body=None):
        url = BASE + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        })
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"{method} {path} -> {e.code}: {e.read().decode()[:500]}") from None

    def list_accounts(self, **filters):
        out, page = [], 1
        while True:
            res = self._req("GET", "/accounts", {**filters, "page": page, "page_size": 100})
            rows = res.get("data", []) if isinstance(res, dict) else res
            out += rows
            total = res.get("total") if isinstance(res, dict) else None
            if not rows or (total is not None and len(out) >= total) or len(rows) < 100:
                break
            page += 1
        return out

    def list_contacts(self):
        out, page = [], 1
        while True:
            res = self._req("GET", "/contacts", {"page": page, "page_size": 100})
            rows = res.get("data", [])
            out += rows
            if not rows or len(out) >= res.get("total", 0):
                break
            page += 1
        return out

    def get_account(self, account_id):
        return self._req("GET", f"/accounts/{account_id}")

    def update_account(self, account_id, fields):
        return self._req("PATCH", f"/accounts/{account_id}", body=fields)

    def create_account(self, fields):
        return self._req("POST", "/accounts", body=fields)
