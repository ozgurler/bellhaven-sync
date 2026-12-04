"""Scrape every Bellhaven community from the public website (stdlib only)."""
import html
import re
import urllib.request
from urllib.parse import urljoin

BASE = "https://analyst-assessment-production.up.railway.app"
UA = {"User-Agent": "bellhaven-sync/1.0"}


def fetch(path):
    req = urllib.request.Request(urljoin(BASE, path), headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8")


def _text(s):
    return html.unescape(re.sub(r"<[^>]+>", "", s)).strip()


def community_links():
    """Slugs from every directory page plus any community linked elsewhere
    (the homepage announces new acquisitions that are not yet in the directory)."""
    slugs, page = [], 1
    while True:
        body = fetch(f"/communities?page={page}")
        found = re.findall(r'href="(/communities/[a-z0-9-]+)"', body)
        slugs += found
        if f'href="/communities?page={page + 1}"' not in body or not found:
            break
        page += 1
    for path in ("/", "/about"):
        slugs += re.findall(r'href="(/communities/[a-z0-9-]+)"', fetch(path))
    seen, out = set(), []
    for s in slugs:
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out


def parse_detail(path, body):
    name = _text(re.search(r"<h1>(.*?)</h1>", body, re.S).group(1))
    fields = dict(
        (_text(k).lower(), v)
        for k, v in re.findall(r"<dt>(.*?)</dt>\s*<dd>(.*?)</dd>", body, re.S)
    )
    addr = fields.get("address", "")
    lines = [_text(x) for x in re.split(r"<br\s*/?>", addr)]
    street = lines[0] if lines else ""
    city = state = zip_ = ""
    if len(lines) > 1:
        m = re.match(r"(.+?),\s*([A-Z]{2})\s+(\d{5})", lines[1])
        if m:
            city, state, zip_ = m.groups()
    care = [_text(b) for b in re.findall(r'<span class="badge">(.*?)</span>', fields.get("care offerings", ""))]
    return {
        "slug": path.rsplit("/", 1)[-1],
        "url": urljoin(BASE, path),
        "name": name,
        "street": street,
        "city": city,
        "state": state,
        "zip": zip_,
        "care_offerings": care,
        "administrator": _text(fields.get("administrator", "")),
        "phone": _text(fields.get("phone", "")),
    }


def scrape():
    return [parse_detail(p, fetch(p)) for p in community_links()]


if __name__ == "__main__":
    import json
    print(json.dumps(scrape(), indent=1))
