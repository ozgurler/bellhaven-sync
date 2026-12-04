"""Local review app. Nothing is written to the CRM until a reviewer clicks Approve.

    python -m sync.review            # http://localhost:8000
"""
import html
import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

from .apply import apply_actions
from .crm import CRM
from .matching import has_billing_lock
from .store import Store

DB = os.environ.get("SYNC_DB", "bellhaven_sync.db")
REVIEWER = os.environ.get("REVIEWER", os.environ.get("USER", "reviewer"))
CRM_BROWSER = os.environ.get("CRM_BROWSER_URL", "")

KIND_LABEL = {
    "chow": ("Change of ownership", "#8a3b12"), "sold": ("Sold / left Bellhaven", "#8a3b12"),
    "reparent": ("Re-parent", "#1f5f8b"), "create": ("New account", "#2e6b3a"),
    "duplicate": ("Duplicate", "#6b4c9a"), "missing": ("Not on website", "#9a6b00"),
    "update": ("Field fix", "#555"),
}
FIELD_ORDER = ["name", "parent_id", "billing_street", "billing_city", "billing_state", "billing_zip",
               "phone", "care_type", "status", "chow_current_account", "duplicate_of_account", "note"]

CSS = """
body{font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;margin:0;background:#f5f4f0;color:#222}
header{background:#2E5D50;color:#fff;padding:14px 24px;display:flex;gap:18px;align-items:center;flex-wrap:wrap}
header h1{font-size:18px;margin:0;font-weight:600} header a{color:#fff;opacity:.85;text-decoration:none;font-size:14px}
header a.on{opacity:1;border-bottom:2px solid #C9A227}
main{max-width:1100px;margin:0 auto;padding:20px}
.card{background:#fff;border:1px solid #e2ded3;border-radius:6px;padding:16px 18px;margin:0 0 14px}
.card h2{font-size:16px;margin:0 0 6px} .badge{color:#fff;font-size:11px;padding:2px 8px;border-radius:10px;margin-right:8px;vertical-align:2px}
.status{float:right;font-size:12px;color:#666} table{border-collapse:collapse;width:100%;font-size:13px;margin:8px 0}
th,td{border-bottom:1px solid #eee;padding:5px 8px;text-align:left;vertical-align:top} th{color:#666;font-weight:600;width:170px}
td.old{color:#a33;text-decoration:line-through} td.new{color:#1d6b2f;font-weight:600}
.ev{font-size:13px;color:#444;background:#faf9f5;border-left:3px solid #C9A227;padding:8px 10px;margin:8px 0}
.sop{border-left-color:#8a3b12} form{display:inline} button{font-size:14px;padding:7px 16px;border-radius:4px;border:1px solid #bbb;cursor:pointer;margin-right:8px}
.ok{background:#2e6b3a;color:#fff;border-color:#2e6b3a} .no{background:#fff;color:#a33;border-color:#a33}
.summary{font-size:14px;margin-bottom:14px} .flash{background:#e7f1fb;border:1px solid #9cc3e6;padding:10px 14px;border-radius:4px;margin-bottom:14px}
.err{background:#fbebeb;border-color:#e3a5a5} input[type=text]{padding:6px;width:280px;font-size:13px}
details summary{cursor:pointer;font-size:12px;color:#666} pre{font-size:12px;white-space:pre-wrap}
.brief{font-size:15px;line-height:1.5;margin:6px 0 10px;color:#1f2a26} details.more{margin:6px 0 4px} details.more[open] summary{margin-bottom:4px}
.overview{background:#fff;border:1px solid #e2ded3;border-radius:6px;padding:12px 18px;margin-bottom:16px;font-size:14px;line-height:1.55}
.overview ul{margin:6px 0 0;padding-left:18px}
"""


def esc(v):
    return html.escape("" if v is None else str(v))


def diff_rows(p):
    """Current vs proposed values for every update action; new-account fields for creates."""
    acc = {a["account_id"]: a for a in p["payload"]["accounts"]}
    out = []
    for act in p["payload"]["actions"]:
        if act["op"] == "create":
            out.append("<tr><th colspan=3>Create new account</th></tr>")
            for k in FIELD_ORDER:
                if k in act["fields"]:
                    v = act["fields"][k]
                    v = f"Bellhaven Senior Living (Parent Account) {v}" if k == "parent_id" else v
                    out.append(f"<tr><th>{k}</th><td></td><td class=new>{esc(v)}</td></tr>")
        else:
            cur = acc.get(act["account_id"], {})
            out.append(f"<tr><th colspan=3>Update {esc(cur.get('name'))} <code>{esc(act['account_id'])}</code></th></tr>")
            for k in FIELD_ORDER:
                if k in act["fields"]:
                    old = cur.get(k, "")
                    if k == "parent_id":
                        old = f"{cur.get('parent_name') or '(none)'} {old}"
                    new = act["fields"][k]
                    if k == "parent_id":
                        new = f"Bellhaven Senior Living (Parent Account) {new}"
                    if new == "$new_id":
                        new = "(id of the new account above)"
                    out.append(f"<tr><th>{k}</th><td class=old>{esc(old)}</td><td class=new>{esc(new)}</td></tr>")
    return "<table><tr><th>Field</th><th>Current</th><th>Proposed</th></tr>" + "".join(out) + "</table>"


def evidence_block(p):
    ev, loc = p["payload"]["evidence"], p["payload"]["location"]
    parts = []
    brief = f"<div class=brief>{esc(ev['brief'])}</div>" if ev.get("brief") else ""
    if loc:
        parts.append(
            f"<b>Website:</b> <a href='{esc(loc['url'])}' target=_blank>{esc(loc['name'])}</a> &middot; "
            f"{esc(loc['street'])}, {esc(loc['city'])}, {esc(loc['state'])} {esc(loc['zip'])} &middot; "
            f"{esc(', '.join(loc['care_offerings']))} &middot; {esc(loc['phone'])} &middot; admin {esc(loc['administrator'])}")
    if ev.get("match_evidence"):
        parts.append("<b>Why this account:</b> " + esc("; ".join(ev["match_evidence"])))
    if ev.get("was_parent"):
        parts.append(f"<b>Current parent:</b> {esc(ev['was_parent'])}")
    if ev.get("why"):
        parts.append("<b>Reasoning:</b> " + esc(ev["why"]))
    if ev.get("name_lookalikes_rejected"):
        parts.append("<b>Look-alikes ruled out:</b> " + esc("; ".join(ev["name_lookalikes_rejected"])))
    html_ = brief + "<details class=more><summary>Evidence</summary><div class=ev>" + "<br>".join(parts) + "</div>"
    if ev.get("sop"):
        html_ += f"<div class='ev sop'><b>Billing SOP:</b> {esc(ev['sop'])}</div>"
    accts = p["payload"]["accounts"]
    if accts:
        rows = "".join(
            f"<tr><td><code>{esc(a['account_id'])}</code></td><td>{esc(a['name'])}</td><td>{esc(a['parent_name'] or '(none)')}</td>"
            f"<td>{esc(a['billing_street'])}, {esc(a['billing_city'])} {esc(a['billing_zip'])}</td><td>{esc(a['status'])}</td>"
            f"<td>${a['lifetime_revenue'] or 0:,.0f} / ${a['outstanding_ar'] or 0:,.0f}</td></tr>" for a in accts)
        html_ += ("<table><tr><th>Account</th><th>Name</th><th>Parent</th><th>Address</th><th>Status</th>"
                  f"<th>Revenue / AR</th></tr>{rows}</table>")
    return html_ + "</details>"


def card(p):
    label, color = KIND_LABEL.get(p["kind"], (p["kind"], "#555"))
    head = (f"<span class=status>{esc(p['status'])}"
            f"{' &middot; ' + esc(p['decided_by']) + ' ' + esc(p['decided_at']) if p['decided_at'] else ''}</span>"
            f"<h2><span class=badge style='background:{color}'>{label}</span>{esc(p['title'])}</h2>")
    body = evidence_block(p) + diff_rows(p)
    if p["status"] == "pending":
        body += (f"<form method=post action='/decide'><input type=hidden name=key value='{p['key']}'>"
                 "<button class=ok name=d value=approve>Approve &amp; write to CRM</button>"
                 "<button class=no name=d value=reject>Reject</button>"
                 "<input type=text name=reason placeholder='Reason (optional, saved with the decision)'></form>")
    if p["result"]:
        body += f"<details><summary>Result</summary><pre>{esc(json.dumps(p['result'], indent=1))}</pre></details>"
    return f"<div class=card id='{p['key']}'>{head}{body}</div>"


OVERVIEW = {
    "chow": "Bellhaven community still under a former owner, with revenue AND outstanding AR: keep the old account for billing, create a new one under Bellhaven, link them.",
    "sold": "No longer on Bellhaven's site and another operator has an account at the same address.",
    "reparent": "Bellhaven community under the wrong parent (or none) without a billing hold: move it to Bellhaven.",
    "create": "On Bellhaven's site, no CRM account at that address: create one.",
    "duplicate": "Several CRM accounts at one address: keep the one with the most history, retire the rest.",
    "missing": "Under Bellhaven in the CRM but not on the site, no sign of a buyer: flag for review.",
    "update": "Correct account and parent, but name/address/phone/care type differ from the site.",
}


def overview(store):
    items = store.list("pending")
    if not items:
        return ""
    counts = {}
    for p in items:
        counts[p["kind"]] = counts.get(p["kind"], 0) + 1
    lis = "".join(f"<li><b>{KIND_LABEL[k][0]} ({counts[k]})</b>: {esc(OVERVIEW[k])}</li>" for k in OVERVIEW if k in counts)
    return (f"<div class=overview><b>What the pipeline found.</b> The scraper read every community on Bellhaven's site "
            f"(directory pages plus homepage and About links), matched each to CRM accounts by address, then checked "
            f"revenue and AR before any parent change. Each card below starts with a plain-English brief; "
            f"open Evidence for the raw data.<ul>{lis}</ul></div>")


def page(store, status, flash=""):
    items = store.list(None if status == "all" else status)
    counts = {s: len(store.list(s)) for s in ("pending", "approved", "rejected", "superseded", "failed")}
    tabs = "".join(f"<a class='{'on' if status == s else ''}' href='/?status={s}'>{s.title()} ({counts.get(s, len(store.list()))})</a>"
                   for s in ("pending", "approved", "rejected", "all"))
    run = store.last_run()
    run_txt = (f"Last pipeline run {esc(run['started_at'])}: {run['locations']} website locations, "
               f"{run['accounts']} CRM accounts, {run['new_props']} new proposals, {run['skipped']} already decided. "
               f"Classification: {esc(run['summary'])}") if run else "No pipeline run yet: python -m sync.run"
    crm_link = f" &middot; <a href='{esc(CRM_BROWSER)}' target=_blank>Open CRM browser</a>" if CRM_BROWSER else ""
    flash_html = f"<div class='flash {'err' if flash.startswith('Failed') else ''}'>{esc(flash)}</div>" if flash else ""
    return (f"<!doctype html><html><head><meta charset=utf-8><title>Bellhaven CRM review</title><style>{CSS}</style></head>"
            f"<body><header><h1>Bellhaven ownership review</h1>{tabs}</header><main>{flash_html}"
            f"<div class=summary>{run_txt}{crm_link}</div>{overview(store) if status == 'pending' else ''}"
            + ("".join(card(p) for p in items) or "<p>Nothing here.</p>") + "</main></body></html>")


class Handler(BaseHTTPRequestHandler):
    store = None
    flash = ""

    def _send(self, body, code=200):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        q = parse_qs(urlparse(self.path).query)
        flash, Handler.flash = Handler.flash, ""
        self._send(page(self.store, q.get("status", ["pending"])[0], flash))

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        form = parse_qs(self.rfile.read(length).decode())
        key, decision = form.get("key", [""])[0], form.get("d", [""])[0]
        reason = form.get("reason", [""])[0]
        p = self.store.get(key)
        if not p or p["status"] != "pending":
            Handler.flash = "That proposal was already decided."
        elif decision == "reject":
            self.store.decide(key, "rejected", REVIEWER, {"reason": reason})
            Handler.flash = f"Rejected: {p['title']}"
        elif decision == "approve":
            try:
                crm = CRM()
                # Re-check the SOP against live data in case revenue/AR changed since the run.
                if p["kind"] == "reparent":
                    live = crm.get_account(p["target"])
                    if has_billing_lock(live):
                        raise RuntimeError("account now has revenue AND outstanding AR; re-run the pipeline so it becomes a CHOW")
                result = apply_actions(crm, p["payload"]["actions"])
                self.store.decide(key, "approved", REVIEWER, {"reason": reason, "writes": result})
                Handler.flash = f"Approved and written to CRM: {p['title']}"
            except Exception as e:  # keep the proposal pending so it can be retried
                Handler.flash = f"Failed, left pending (safe to retry; a retry reuses anything already created): {e}"
        self.send_response(303)
        self.send_header("Location", f"/#{key}" if Handler.flash.startswith("Failed") else "/")
        self.end_headers()

    def log_message(self, *a):
        pass


def main():
    Handler.store = Store(DB)
    port = int(os.environ.get("PORT", 8000))
    print(f"Review app on http://localhost:{port}  (db: {DB})")
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
