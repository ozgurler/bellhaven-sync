"""Match website locations to CRM accounts and turn the differences into proposals.

Everything here is deterministic: same inputs -> same proposals. No LLM calls.
"""
import hashlib
import json
import re
from difflib import SequenceMatcher

BELLHAVEN_PARENT_NAME = "Bellhaven Senior Living (Parent Account)"

# Website care offering -> CRM care_type vocabulary
CARE_MAP = {
    "assisted living": "Assisted Living",
    "memory support": "Memory Care",
    "memory care": "Memory Care",
    "short-term rehabilitation & nursing": "Skilled Nursing",
    "skilled nursing": "Skilled Nursing",
    "independent living": "Independent Living",
}

STREET_ABBR = {
    "street": "st", "avenue": "ave", "av": "ave", "road": "rd", "boulevard": "blvd",
    "drive": "dr", "lane": "ln", "pike": "pike", "pk": "pike", "court": "ct",
    "place": "pl", "parkway": "pkwy", "highway": "hwy", "square": "sq",
    "north": "n", "south": "s", "east": "e", "west": "w",
    "northwest": "nw", "northeast": "ne", "southwest": "sw", "southeast": "se",
}
NAME_NOISE = {"the", "of", "at", "and", "bellhaven", "senior", "living", "care", "center",
              "centre", "health", "healthcare", "nursing", "rehabilitation", "rehab", "manor"}


def norm_street(s):
    s = re.sub(r"[^a-z0-9 ]", " ", (s or "").lower())
    return " ".join(STREET_ABBR.get(t, t) for t in s.split())


def norm_name(s):
    s = (s or "").lower().replace("&", " and ")
    s = re.sub(r"\brehab\b", "rehabilitation", s)
    s = s.replace("health care", "healthcare").replace("centre", "center")
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", s).split())


def name_core(s):
    return " ".join(t for t in norm_name(s).split() if t not in NAME_NOISE)


def similarity(a, b):
    return round(SequenceMatcher(None, norm_name(a), norm_name(b)).ratio(), 2)


def norm_phone(p):
    return re.sub(r"\D", "", p or "")[-10:]


def is_po_box(street):
    return bool(re.match(r"\s*p\.?\s*o\.?\s*box", street or "", re.I))


def proposal_key(kind, target, changes):
    """Stable id: same kind + target + intended change -> same key across runs."""
    # Notes carry today's date, so they are left out of the key; otherwise a rejected
    # proposal would come back tomorrow with a new key.
    stable = [{**a, "fields": {k: v for k, v in a.get("fields", {}).items() if k != "note"}} for a in changes]
    raw = json.dumps([kind, target, stable], sort_keys=True)
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def find_parent_id(accounts, name):
    for a in accounts:
        if a["name"] == name and not a.get("parent_id"):
            return a["account_id"]
    raise SystemExit(f"Parent account not found: {name}")


def is_retired(acct):
    """Accounts already resolved as duplicates or superseded by a CHOW successor."""
    # A CHOW'd account is deliberately left Active under its old parent for billing,
    # so chow_current_account alone marks it as superseded.
    return bool(acct.get("duplicate_of_account")) or bool(acct.get("chow_current_account"))


def has_billing_lock(acct):
    """SOP: revenue history AND outstanding AR > 0 -> preserve the old account."""
    return (acct.get("lifetime_revenue") or 0) > 0 and (acct.get("outstanding_ar") or 0) > 0


def location_matches(loc, accounts):
    """Candidate accounts for a website location, strongest evidence first.

    Address (street + zip) is the anchor. Names are too unreliable on their own:
    facilities get rebranded, and the CRM has same-name facilities in other states.
    """
    out = []
    loc_street = norm_street(loc["street"])
    for a in accounts:
        if a.get("parent_id") == "" and a["name"].endswith("(Parent Account)"):
            continue
        evidence = []
        same_street = norm_street(a["billing_street"]) == loc_street and loc_street != ""
        same_zip = a["billing_zip"] == loc["zip"]
        same_city = a["billing_city"].lower() == loc["city"].lower() and a["billing_state"] == loc["state"]
        same_phone = norm_phone(a["phone"]) == norm_phone(loc["phone"]) != ""
        sim = similarity(a["name"], loc["name"])
        core_match = name_core(a["name"]) == name_core(loc["name"]) != ""
        if same_street and (same_zip or same_city):
            evidence.append("street address matches")
        elif same_street:
            evidence.append("street matches but city/zip differ")
        if same_zip:
            evidence.append("zip matches")
        if same_phone:
            evidence.append("phone matches")
        if sim >= 0.85 or core_match:
            evidence.append(f"name matches (similarity {sim})")
        # Decide whether this is the same facility.
        # Same facility only when the address agrees, or the phone agrees in the same city.
        # Name + city alone is NOT enough: the CRM holds different facilities with
        # similar names in the same town (e.g. Maplewood Senior Care Center).
        strong = (same_street and (same_zip or same_city)) or (same_phone and same_city)
        if strong:
            out.append({"account": a, "evidence": evidence, "name_similarity": sim,
                        "street_exact": same_street, "phone_match": same_phone})
    return out


def pick_survivor(cands, parent_id, contacts_by_acct, loc):
    """When several accounts are the same facility, keep the one with the most history."""
    def score(c):
        a = c["account"]
        return (
            1 if (a.get("lifetime_revenue") or 0) > 0 else 0,       # billing history lives here
            1 if a.get("parent_id") == parent_id else 0,             # already linked correctly
            len(contacts_by_acct.get(a["account_id"], [])),          # relationships live here
            1 if any(ct["name"] == loc.get("administrator") for ct in contacts_by_acct.get(a["account_id"], [])) else 0,
            1 if c["phone_match"] else 0,
            1 if a.get("status") == "Active" else 0,
            c["name_similarity"],
        )
    ranked = sorted(cands, key=score, reverse=True)
    return ranked[0], ranked[1:]


def survivor_reason(surv, others, parent_id, contacts_by_acct, admin=""):
    a = surv["account"]
    if (a.get("lifetime_revenue") or 0) > 0 and not any((o["account"].get("lifetime_revenue") or 0) > 0 for o in others):
        return "it is the only one with billing history"
    if a.get("parent_id") == parent_id and not any(o["account"].get("parent_id") == parent_id for o in others):
        return "it is the one already under Bellhaven"
    n = len(contacts_by_acct.get(a["account_id"], []))
    if n and all(len(contacts_by_acct.get(o["account"]["account_id"], [])) < n for o in others):
        return "it holds the facility's contacts"
    def has_admin(c):
        return any(ct["name"] == admin for ct in contacts_by_acct.get(c["account"]["account_id"], []))
    if admin and has_admin(surv) and not any(has_admin(o) for o in others):
        return f"its contacts include {admin}, the administrator listed on the website"
    if surv["phone_match"] and not any(o["phone_match"] for o in others):
        return "its phone matches the website"
    return "none of the records has revenue or contacts, so the name closest to the website wins (a judgment call: reject if you prefer another)"


def money(v):
    return f"${(v or 0):,.0f}"


def describe_fields(acct, fields):
    labels = {"name": "name", "billing_street": "street", "billing_city": "city", "billing_state": "state",
              "billing_zip": "zip", "phone": "phone", "care_type": "care type"}
    parts = []
    for k, v in fields.items():
        if k in labels:
            old = acct.get(k) or "(blank)"
            if k == "billing_street" and is_po_box(old):
                parts.append(f"street ({old} is a PO Box, website has {v})")
            elif k in ("name", "billing_street", "billing_zip"):
                parts.append(f"{labels[k]} \"{old}\" \u2192 \"{v}\"")
            else:
                parts.append(labels[k])
    return ", ".join(parts)


def desired_fields(loc, acct):
    """Field-level fixes the website supports for an account we keep."""
    changes = {}
    if " ".join(re.sub(r"[^a-z0-9& ]", " ", acct["name"].lower()).split()) != \
            " ".join(re.sub(r"[^a-z0-9& ]", " ", loc["name"].lower()).split()):
        changes["name"] = loc["name"]
    if norm_street(acct["billing_street"]) != norm_street(loc["street"]) or is_po_box(acct["billing_street"]):
        changes["billing_street"] = loc["street"]
    if acct["billing_city"].lower() != loc["city"].lower():
        changes["billing_city"] = loc["city"]
    if acct["billing_state"] != loc["state"]:
        changes["billing_state"] = loc["state"]
    if acct["billing_zip"] != loc["zip"]:
        changes["billing_zip"] = loc["zip"]
    if norm_phone(acct["phone"]) != norm_phone(loc["phone"]):
        changes["phone"] = loc["phone"]
    web_care = [CARE_MAP.get(c.lower(), c) for c in loc["care_offerings"]]
    if web_care and acct.get("care_type") not in web_care:
        changes["care_type"] = web_care[0]
    return changes


def new_account_fields(loc, parent_id):
    web_care = [CARE_MAP.get(c.lower(), c) for c in loc["care_offerings"]]
    return {
        "name": loc["name"], "parent_id": parent_id,
        "billing_street": loc["street"], "billing_city": loc["city"],
        "billing_state": loc["state"], "billing_zip": loc["zip"],
        "phone": loc["phone"], "care_type": web_care[0] if web_care else "",
        "status": "Active",
    }


def snapshot(a):
    keys = ["account_id", "name", "parent_id", "parent_name", "billing_street", "billing_city",
            "billing_state", "billing_zip", "phone", "care_type", "status", "lifetime_revenue",
            "outstanding_ar", "chow_current_account", "duplicate_of_account", "note"]
    return {k: a.get(k) for k in keys}


def build_proposals(locations, accounts, contacts, today):
    parent_id = find_parent_id(accounts, BELLHAVEN_PARENT_NAME)
    by_id = {a["account_id"]: a for a in accounts}
    live = [a for a in accounts if not is_retired(a)]
    contacts_by_acct = {}
    for ct in contacts:
        if ct.get("is_active", True):
            contacts_by_acct.setdefault(ct["account_id"], []).append(ct)

    proposals, report, claimed = [], [], set()

    def add(kind, target, title, actions, evidence, loc=None, accts=()):
        key = proposal_key(kind, target, actions)
        proposals.append({
            "key": key, "kind": kind, "target": target, "title": title,
            "actions": actions, "evidence": evidence, "location": loc,
            "accounts": [snapshot(a) for a in accts],
        })

    for loc in locations:
        cands = location_matches(loc, live)
        src = {"website": loc["url"]}
        if not cands:
            add("create", f"web:{loc['slug']}", f"Create account: {loc['name']}",
                [{"op": "create", "fields": new_account_fields(loc, parent_id)}],
                {**src, "brief": f"{loc['name']} is listed on the Bellhaven website ({loc['street']}, {loc['city']}, {loc['state']}) but no CRM account exists at that address or with its phone number. Create a new account under Bellhaven."
                 + (" Similar names in the CRM were ruled out because they are at different addresses." if any(
                     (name_core(a["name"]) and name_core(a["name"]) == name_core(loc["name"])) or
                     (similarity(a["name"], loc["name"]) >= 0.6 and a["billing_city"].lower() == loc["city"].lower()) for a in accounts) else ""),
                 "why": "No CRM account at this address, zip or phone. Name-only look-alikes elsewhere were ignored.",
                 "name_lookalikes_rejected": [
                     f"{a['name']} ({a['billing_street']}, {a['billing_city']}, {a['billing_state']}) - different address"
                     for a in accounts
                     if (name_core(a["name"]) and name_core(a["name"]) == name_core(loc["name"]))
                     or (similarity(a["name"], loc["name"]) >= 0.6 and a["billing_city"].lower() == loc["city"].lower())]},
                loc)
            report.append((loc["name"], "new", "-"))
            continue

        survivor, dups = pick_survivor(cands, parent_id, contacts_by_acct, loc)
        acct = survivor["account"]
        why_keep = survivor_reason(survivor, dups, parent_id, contacts_by_acct, loc.get("administrator", "")) if dups else ""
        claimed.update(c["account"]["account_id"] for c in cands)

        for d in dups:
            da = d["account"]
            add("duplicate", da["account_id"], f"Mark duplicate: {da['name']} -> {acct['name']}",
                [{"op": "update", "account_id": da["account_id"], "fields": {
                    "duplicate_of_account": acct["account_id"], "status": "Inactive",
                    "note": f"{today}: duplicate of {acct['account_id']} ({loc['name']}, {loc['street']}, {loc['city']}). Same facility per Bellhaven website; kept the record with more history."}}],
                {**src, "match_evidence": d["evidence"],
                 "brief": f"{len(cands)} CRM accounts sit at {loc['street']}, {loc['city']}, which is one facility ({loc['name']} on the website). "
                          f"Keeping {acct['name']} ({acct.get('parent_name') or 'no parent'}) because {why_keep}. "
                          f"{da['name']} ({da.get('parent_name') or 'no parent'}, revenue {money(da.get('lifetime_revenue'))}) becomes Inactive and points to it.",
                 "why": "Same physical address as the surviving record. Survivor chosen by revenue history, correct parent, contacts, phone, then name similarity."},
                loc, [da, acct])

        fields = desired_fields(loc, acct)
        wrong_parent = acct.get("parent_id") != parent_id
        if wrong_parent and has_billing_lock(acct):
            new_fields = new_account_fields(loc, parent_id)
            add("chow", acct["account_id"], f"Change of ownership (billing hold): {loc['name']}",
                [{"op": "create", "fields": {**new_fields, "note": f"{today}: CHOW successor of {acct['account_id']} (was under {acct.get('parent_name') or 'no parent'})."}, "save_as": "new_id"},
                 {"op": "update", "account_id": acct["account_id"], "fields": {"chow_current_account": "$new_id"}}],
                {**src, "match_evidence": survivor["evidence"],
                 "brief": f"{loc['name']} is a Bellhaven community on the website, but its CRM account is still under {acct.get('parent_name') or 'no parent'}. "
                          f"It has {money(acct['lifetime_revenue'])} revenue and {money(acct['outstanding_ar'])} outstanding AR, so billing needs the old account kept: "
                          f"it stays exactly as it is, a new account is created under Bellhaven, and the old one's chow_current_account points to the new one.",
                 "sop": f"lifetime_revenue={acct['lifetime_revenue']}, outstanding_ar={acct['outstanding_ar']} -> both > 0, so the old account is preserved as-is and a new account is created under Bellhaven."},
                loc, [acct])
            report.append((loc["name"], "chow", acct["account_id"]))
        elif wrong_parent:
            add("reparent", acct["account_id"], f"Re-parent to Bellhaven: {acct['name']}",
                [{"op": "update", "account_id": acct["account_id"], "fields": {"parent_id": parent_id, **fields}}],
                {**src, "match_evidence": survivor["evidence"],
                 "brief": f"{loc['name']} is a Bellhaven community on the website, but its CRM account is under {acct.get('parent_name') or 'no parent'}. "
                          f"Revenue {money(acct['lifetime_revenue'])}, outstanding AR {money(acct['outstanding_ar'])}: not both above zero, so the existing account moves to Bellhaven directly"
                          + (f", with these fixes from the website: {describe_fields(acct, fields)}." if fields else "."),
                 "sop": f"lifetime_revenue={acct['lifetime_revenue']}, outstanding_ar={acct['outstanding_ar']} -> not both > 0, so re-parent the existing account directly.",
                 "was_parent": acct.get("parent_name") or "(none)"},
                loc, [acct])
            report.append((loc["name"], "reparent", acct["account_id"]))
        elif fields:
            add("update", acct["account_id"], f"Fix fields: {acct['name']}",
                [{"op": "update", "account_id": acct["account_id"], "fields": fields}],
                {**src, "match_evidence": survivor["evidence"],
                 "brief": f"Already under Bellhaven and matched to {loc['name']} by {', '.join(survivor['evidence'][:2])}. "
                          f"The website disagrees on {describe_fields(acct, fields)}, so update the CRM to match the website."},
                loc, [acct])
            report.append((loc["name"], "fix", acct["account_id"]))
        else:
            report.append((loc["name"], "ok", acct["account_id"]))

    # Bellhaven accounts that are no longer on the website.
    web_streets = {norm_street(l["street"]) for l in locations}
    for a in live:
        if a.get("parent_id") != parent_id or a["account_id"] in claimed:
            continue
        if a.get("status") == "Needs Review" and "not listed on the Bellhaven website" in (a.get("note") or ""):
            continue
        successors = [o for o in live if o is not a and o.get("parent_id") not in ("", parent_id)
                      and norm_street(o["billing_street"]) == norm_street(a["billing_street"])
                      and o["billing_zip"] == a["billing_zip"]]
        if successors:
            s = successors[0]
            if has_billing_lock(a):
                actions = [{"op": "update", "account_id": a["account_id"], "fields": {"chow_current_account": s["account_id"]}}]
                sop = (f"lifetime_revenue={a['lifetime_revenue']}, outstanding_ar={a['outstanding_ar']} -> both > 0, so the old account keeps its parent. "
                       f"The facility already has an account under its new owner ({s['parent_name']}), so that account is the CHOW successor instead of creating another one.")
            else:
                actions = [{"op": "update", "account_id": a["account_id"], "fields": {
                    "duplicate_of_account": s["account_id"], "status": "Inactive",
                    "note": f"{today}: facility sold; now {s['name']} under {s['parent_name']}."}}]
                sop = "No billing hold, so the stale Bellhaven copy is retired as a duplicate of the new owner's account."
            owner = s['parent_name'].replace(' (Parent Account)', '')
            title = (f"Change of ownership (billing hold): {a['name']} \u2192 {owner}" if has_billing_lock(a)
                     else f"Sold to {owner}: {a['name']}")
            brief = (f"{a['name']} is no longer on the Bellhaven website, and {s['name']} under {owner} has an account at the same address, so the facility was sold. "
                     + (f"It has {money(a['lifetime_revenue'])} revenue and {money(a['outstanding_ar'])} AR, so it is a billing hold: the old account keeps its Bellhaven parent and points to {s['name']}, the new owner's existing account, as its successor (no new account, because one already exists)."
                        if has_billing_lock(a) else
                        "No billing hold, so the stale Bellhaven record is retired as a duplicate of the new owner's account."))
            add("sold", a["account_id"], title,
                actions, {"brief": brief, "why": "Not on the Bellhaven website; another operator has an account at the same address.",
                          "sop": sop, "successor": snapshot(s)}, None, [a, s])
            report.append((a["name"], "sold", a["account_id"]))
        else:
            add("missing", a["account_id"], f"Not on website: {a['name']}",
                [{"op": "update", "account_id": a["account_id"], "fields": {
                    "status": "Needs Review",
                    "note": f"{today}: not listed on the Bellhaven website and no other operator found at this address. Parent left unchanged until ownership is confirmed."}}],
                {"brief": f"{a['name']} ({a['billing_city']}, {a['billing_state']}) is under Bellhaven in the CRM but is not on the website, and no other operator has an account at its address. "
                          "Without evidence of a buyer, flag it as Needs Review with a note instead of deactivating or moving it.",
                 "why": "Under the Bellhaven parent in the CRM but not on bellhaven's community directory or homepage. No evidence of a new owner, so flag rather than re-parent or deactivate."},
                None, [a])
            report.append((a["name"], "missing", a["account_id"]))

    return proposals, report
