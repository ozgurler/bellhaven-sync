"""Offline tests against a snapshot of the sandbox: approve everything in a fake CRM,
re-run the matcher, and expect nothing new. Run: python -m tests.test_pipeline"""
import copy
import json
import os

from sync.apply import apply_actions
from sync.matching import build_proposals
from sync.store import Store

HERE = os.path.dirname(__file__)
FIX = lambda n: json.load(open(os.path.join(HERE, "fixtures", n)))


class FakeCRM:
    def __init__(self, accounts):
        self.accounts = {a["account_id"]: copy.deepcopy(a) for a in accounts}
        self.n = 0
        self.fail_updates = 0

    def create_account(self, fields):
        self.n += 1
        aid = f"NEW{self.n:04d}"
        self.accounts[aid] = {"account_id": aid, "parent_name": "", "lifetime_revenue": 0, "outstanding_ar": 0,
                              "chow_current_account": "", "duplicate_of_account": "", "note": "", **fields}
        return {"account_id": aid}

    def update_account(self, aid, fields):
        if self.fail_updates > 0:
            self.fail_updates -= 1
            raise RuntimeError("simulated API failure")
        self.accounts[aid].update(fields)
        return {"account_id": aid}

    def get_account(self, aid):
        return self.accounts[aid]

    def list_accounts(self, **f):
        return [a for a in self.accounts.values()
                if all(a.get({"zip": "billing_zip"}.get(k, k)) == v for k, v in f.items())]


def main():
    web, crm0, contacts = FIX("web.json"), FIX("crm.json"), FIX("contacts.json")
    props, report = build_proposals(web, crm0, contacts, "2026-12-02")
    kinds = {p["title"]: p for p in props}

    # SOP checks
    assert "Change of ownership (billing hold): Bellhaven of Tiffin" in kinds
    assert "Change of ownership (billing hold): Bellhaven of Marietta" in kinds
    lima = kinds["Re-parent to Bellhaven: Bellhaven Crossings of Lima"]  # revenue but no AR -> direct
    assert lima["actions"][0]["fields"]["parent_id"]
    # Same-name facility in another state must not match
    assert "Create account: Amberly Manor" in kinds
    assert not any("Maplewood Senior Care Center" in t for t in kinds)

    # Retry safety: a CHOW whose second step fails must not create a second account on retry
    flaky = FakeCRM(crm0)
    chow = kinds["Change of ownership (billing hold): Bellhaven of Tiffin"]
    flaky.fail_updates = 1
    try:
        apply_actions(flaky, chow["actions"])
        raise AssertionError("expected simulated failure")
    except RuntimeError:
        pass
    res = apply_actions(flaky, chow["actions"])
    assert flaky.n == 1 and res[0]["reused_existing"], "retry created a duplicate account"

    fake = FakeCRM(crm0)
    for p in props:
        apply_actions(fake, p["actions"])
    after, _ = build_proposals(web, list(fake.accounts.values()), contacts, "2026-12-03")
    assert after == [], [p["title"] for p in after]

    # Old CHOW accounts untouched except the pointer
    old = fake.accounts["001U6RW32TY0WSXZZB"]
    assert old["parent_id"] == "001FWSQ30SFW6S7604" and old["chow_current_account"].startswith("NEW")

    # Store: rejected proposals are not re-proposed on a later day
    db = Store(":memory:")
    db.upsert_proposals(props)
    db.decide(props[0]["key"], "rejected", "test")
    props2, _ = build_proposals(web, crm0, contacts, "2026-12-09")
    new, skipped = db.upsert_proposals(props2)
    assert new == 0 and skipped == 1, (new, skipped)
    print(f"ok: {len(props)} proposals, all applied cleanly, re-run proposes nothing, rejected stays rejected")


if __name__ == "__main__":
    main()
