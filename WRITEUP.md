# Writeup (draft, edit before submitting)

## Matching approach
I treat the physical address as the identity of a facility and the name as a label that changes. Names in this data were renamed (Riverbend Manor → Bellhaven of Chagrin Falls), carried over from prior operators (Cedar Trail of Zanesville), or reused by unrelated facilities (an Amberly Manor in Colorado Springs). An account matches a website location only when the normalized street plus zip or city agree, or the phone agrees in the same city. Everything else is evidence, not a match.

From there each location falls into one bucket:
- **Confident match**, no change (10)
- **Field fix** (15): renames, a PO Box replaced by the street address, a wrong zip, phones, care type
- **Re-parent** (4): Lima and Findlay (revenue but no AR), Zanesville and Kettering (no revenue)
- **CHOW** (2): Marietta and Tiffin have revenue and outstanding AR, so the old Cedar Trail accounts stay as they are, new accounts are created under Bellhaven, and `chow_current_account` points to them
- **New account** (4): Batavia, Carlisle, Union Square, Amberly Manor (Hudson)
- **Duplicates** (7) at five addresses (Kettering, Monroe, Port Clinton, Erie, Owosso): the record with the most history survives, the rest are Inactive with `duplicate_of_account`
- **Sold** (1): Sandusky is gone from the website and Millstone has an account at the same address. Sandusky has revenue and AR, so I kept its parent and pointed `chow_current_account` at Millstone's existing account rather than creating a third record for the same building.
- **Not on website, no evidence of a buyer** (2): Alliance and Coldwater are set to Needs Review with a note. I didn't deactivate or re-parent them on absence alone.

## Judgment calls
- **Kettering** has three records (Harborview, Cedar Trail, no parent), none with revenue or contacts. The survivor is picked by name similarity, and a reviewer can reject that choice.
- **Union Square Senior Living** (Juniper, 240 Market St, New Albany) looks like *Bellhaven at Union Square* (118 Union Square Dr), but the street and phone differ. I created a new account and left the Juniper record alone, with the look-alike shown as evidence.
- **Phone numbers** are updated from the website, since the facility's own site is the better source for its main line.

## How I used AI
[Edit to match what you did.] I used Claude to explore the API and the site, draft the scraper, matcher, review app and tests, and stress-test edge cases. I set the matching rules and the SOP interpretation, checked each class of proposal against the raw data, and reviewed every proposal myself in the app before approving. The pipeline itself makes no LLM calls: every decision is deterministic and explainable from the evidence shown.

## What I'd build next
- A stable external key (CMS CCN or a state license number) instead of addresses, plus USPS address standardization
- A diff alert when the website changes (new community, removed community), instead of a full daily re-match
- Survivor choice that also moves contacts and opportunities onto the surviving record
- Writing an audit note to the CRM for every approved change, and a Slack digest of the pending queue
- An LLM step only for low-confidence name matches, with its reasoning shown as evidence and never auto-approved
