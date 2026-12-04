"""Daily pipeline: scrape -> pull CRM -> match -> store proposals. Writes nothing to the CRM.

    python -m sync.run            # normal daily run
    python -m sync.run --report   # also print the per-location classification
"""
import argparse
import os
from collections import Counter
from datetime import date

from .crm import CRM
from .matching import build_proposals
from .scraper import scrape
from .store import Store


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.environ.get("SYNC_DB", "bellhaven_sync.db"))
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()

    crm, store = CRM(), Store(args.db)
    locations = scrape()
    accounts = crm.list_accounts()
    contacts = crm.list_contacts()
    proposals, report = build_proposals(locations, accounts, contacts, date.today().isoformat())
    new, skipped = store.upsert_proposals(proposals)
    summary = dict(Counter(r[1] for r in report))
    store.log_run(len(locations), len(accounts), new, skipped, summary)

    print(f"{len(locations)} website locations, {len(accounts)} CRM accounts")
    print(f"classification: {summary}")
    print(f"{len(proposals)} proposals this run: {new} new, {skipped} already decided (not re-proposed)")
    print(f"pending review: {len(store.list('pending'))}")
    if args.report:
        for name, status, acct in sorted(report, key=lambda r: r[1]):
            print(f"  {status:9} {acct:20} {name}")


if __name__ == "__main__":
    main()
