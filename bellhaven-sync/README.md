# Bellhaven ownership sync

Keeps the CRM's picture of which facilities Bellhaven Senior Living owns in line with Bellhaven's website.
It runs daily, proposes changes with evidence, and writes nothing until a person approves it.

Pure Python 3.9+ standard library. No packages to install.

## Run it

```bash
export CRM_TOKEN=bh_xxx                 # your sandbox token
python3 -m sync.run --report            # scrape + match + queue proposals (no CRM writes)
python3 -m sync.review                  # review app at http://localhost:8000
python3 -m tests.test_pipeline          # offline tests on a snapshot of the sandbox
```

Optional: `CRM_BROWSER_URL` adds a link to the CRM browser in the app header, and `REVIEWER` sets the name recorded with each decision.

## How it works

```
website ──scraper──┐
                   ├─> matching (deterministic) ─> proposals ─> SQLite queue ─> review app ─approve─> CRM API
CRM API ──accounts─┘        evidence + SOP check                   decisions log        (reject = logged, no write)
        └─contacts
```

| File | Role |
| --- | --- |
| `sync/scraper.py` | Every community from the paginated directory **plus** any community linked from the homepage or About page (Findlay is only announced on the homepage). Parses name, street, city, state, zip, care offerings, administrator, phone. |
| `sync/crm.py` | Paginated API client for accounts and contacts. |
| `sync/matching.py` | Links each location to CRM accounts and classifies it. All rules live here. |
| `sync/store.py` | SQLite queue and decision log. This is what makes re-runs safe. |
| `sync/apply.py` | Runs an approved proposal's API calls in order (e.g. create, then point the old account at the new id). |
| `sync/review.py` | Local review app: evidence, current vs proposed values, SOP check, Approve / Reject. |
| `.github/workflows/daily-sync.yml`, `crontab.txt` | Daily schedule (either one). The workflow commits `bellhaven_sync.db` back to the repo after each run, so the decision log travels with the code. |

## Matching rules

1. **Address is the anchor.** A CRM account is the same facility when the normalized street matches (St/Street, W/West, Pike/Pk, etc.) and the zip or city matches, or when the phone matches within the same city. A name alone never matches: the CRM has an *Amberly Manor* in Colorado Springs, a *Maplewood Senior Care Center* in Maplewood, and a *Union Square Senior Living* in New Albany, none of which is the Bellhaven facility.
2. **Several accounts at one address = duplicates.** The survivor is the record with the most history, in this order: revenue history, already under Bellhaven, number of contacts, the website's administrator among its contacts, phone match, active status, then name similarity. Losers get `duplicate_of_account` = survivor, `status` = Inactive, and a note.
3. **Survivor under the wrong parent:**
   * revenue > 0 **and** outstanding AR > 0 → **CHOW**: the old account is left exactly as it is, a new account is created under Bellhaven, and `chow_current_account` on the old account points to it;
   * otherwise → re-parent the existing account directly, together with any field fixes.
4. **Survivor already under Bellhaven** → fix only fields the website contradicts: name, street (including PO Box → physical address), city, state, zip, phone, care type (website offerings mapped to CRM values: *Short-Term Rehabilitation & Nursing* → Skilled Nursing, *Memory Support* → Memory Care).
5. **No account** → create one under Bellhaven. Rejected look-alikes are listed as evidence.
6. **Bellhaven account not on the website:**
   * another operator has an account at the same address → it was sold. With a billing hold, the old account keeps its parent and `chow_current_account` points to the new owner's existing account. Without one, it's retired as a duplicate of that account;
   * no evidence of a new owner → `status` = Needs Review with a note. The parent is left alone until someone confirms.

## Re-run safety

Each proposal has a key: a hash of kind + target + the intended field values. Notes are left out of the hash because they carry a date.

* A key that was already **approved or rejected** is never queued again.
* Approved changes show up in the CRM, so the next run finds nothing to do for them. Accounts with `duplicate_of_account` or `chow_current_account` set count as resolved and are excluded from matching.
* A pending proposal that a later run no longer produces (because the CRM or website changed) becomes `superseded`.
* If the website changes again later, the intended values change, so the key changes and a new proposal appears.

The decision log is `bellhaven_sync.db`. It's committed to the repo, and the GitHub Actions run commits it back after each run, so a scheduled run on GitHub knows every decision made in the local review app. Setup: add a `CRM_TOKEN` repository secret, then Actions → bellhaven-daily-sync → Run workflow. To review a GitHub run's proposals, `git pull` and start the review app.

`tests/test_pipeline.py` applies every proposal to a fake CRM, re-runs the matcher, and asserts that it proposes nothing. It also checks that a rejected proposal stays rejected on a later run.

## Safety at approval time

The app re-reads the live account before a re-parent and refuses it if the account now has a billing hold. If an API call fails, the proposal stays pending and can be retried: a create first checks for an account already under that parent at that address and reuses it, so a retry never creates a second account. After each create the app re-reads the new account and patches any field that did not land.
