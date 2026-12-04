"""Execute an approved proposal's actions against the CRM, in order.

Safe to retry: a create first checks whether the account already exists under that
parent at that address (e.g. an earlier attempt created it and a later step failed),
and reuses it instead of creating a second one.
"""
from .matching import norm_street


def _existing(crm, fields):
    if not (fields.get("parent_id") and fields.get("billing_street") and fields.get("billing_zip")):
        return None
    for a in crm.list_accounts(parent_id=fields["parent_id"], zip=fields["billing_zip"]):
        if (a.get("parent_id") == fields["parent_id"] and a.get("billing_zip") == fields["billing_zip"]
                and norm_street(a.get("billing_street")) == norm_street(fields["billing_street"])
                and not a.get("duplicate_of_account") and not a.get("chow_current_account")):
            return a["account_id"]
    return None


def apply_actions(crm, actions):
    saved, results = {}, []
    for act in actions:
        fields = {k: (saved[v[1:]] if isinstance(v, str) and v.startswith("$") and v[1:] in saved else v)
                  for k, v in act.get("fields", {}).items()}
        if act["op"] == "create":
            new_id, reused = _existing(crm, fields), True
            if not new_id:
                reused = False
                res = crm.create_account(fields)
                new_id = (res or {}).get("account_id") or ((res or {}).get("data") or {}).get("account_id") \
                    or _existing(crm, fields)
                if not new_id:
                    raise RuntimeError(f"create returned no account_id: {res}")
            # Verify what landed and patch anything the create call did not store.
            live = crm.get_account(new_id)
            missing = {k: v for k, v in fields.items() if (live.get(k) or "") != v}
            if missing:
                crm.update_account(new_id, missing)
            if act.get("save_as"):
                saved[act["save_as"]] = new_id
            results.append({"op": "create", "account_id": new_id, "reused_existing": reused,
                            "patched_after_create": sorted(missing)})
        elif act["op"] == "update":
            crm.update_account(act["account_id"], fields)
            results.append({"op": "update", "account_id": act["account_id"], "fields": sorted(fields)})
        else:
            raise ValueError(f"unknown op {act['op']}")
    return results
