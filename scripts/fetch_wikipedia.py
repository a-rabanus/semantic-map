"""Download English Wikipedia articles as markdown, for a reproducible test corpus.

Usage:
    python scripts/fetch_wikipedia.py TOPICS.json OUT_DIR [--per-category N]

TOPICS.json: {"topic-name": {"articles": [titles...], "categories": [names...]}, ...}
Each article is saved to OUT_DIR/<topic>/<Title>.md with a small front matter (title,
url, page id, revision id, retrieval date, licence). Wikipedia text is CC BY-SA 4.0.
A manifest.json lists every article and every title or category that failed.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import time
from pathlib import Path

import httpx

API = "https://en.wikipedia.org/w/api.php"
HEADERS = {"User-Agent": "semantic-map-test-corpus/0.1 (https://github.com/; local research use)"}
SKIP_SECTIONS = {"See also", "References", "External links", "Further reading", "Notes",
                 "Bibliography", "Sources", "Citations", "Footnotes"}


def api(client: httpx.Client, **params) -> dict:
    params |= {"format": "json", "formatversion": 2, "maxlag": 5}
    for attempt in range(6):
        r = client.get(API, params=params)
        if r.status_code == 200 and "error" not in r.json():
            return r.json()
        # Rate limited (429) or lagged: honour Retry-After, else back off exponentially.
        time.sleep(float(r.headers.get("Retry-After", 2 ** attempt)))
    r.raise_for_status()
    raise RuntimeError(r.json().get("error"))


def category_members(client: httpx.Client, category: str, limit: int) -> list[str]:
    data = api(client, action="query", list="categorymembers", cmtitle=f"Category:{category}",
               cmnamespace=0, cmlimit=limit, cmtype="page")
    return [m["title"] for m in data["query"]["categorymembers"]]


def to_markdown(extract: str) -> str:
    """Turn '== Heading ==' section markers into markdown headings; drop reference sections."""
    out, skipping = [], False
    for line in extract.splitlines():
        m = re.match(r"^(={2,6})\s*(.*?)\s*\1$", line)
        if m:
            level, title = len(m.group(1)), m.group(2)
            skipping = level == 2 and title in SKIP_SECTIONS or (skipping and level > 2)
            if not skipping:
                out.append(f"{'#' * level} {title}")
            continue
        if not skipping:
            out.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip() + "\n"


def fetch_article(client: httpx.Client, title: str) -> dict | None:
    data = api(client, action="query", prop="extracts|info", titles=title, explaintext=1,
               exsectionformat="wiki", redirects=1, inprop="url")
    page = data["query"]["pages"][0]
    if page.get("missing") or not page.get("extract"):
        return None
    return {"title": page["title"], "pageid": page["pageid"], "revid": page["lastrevid"],
            "url": page["fullurl"], "text": to_markdown(page["extract"])}


def safe_name(title: str) -> str:
    return re.sub(r"[^\w\-. ()]", "_", title).strip()[:150]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("topics", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--per-category", type=int, default=60)
    ap.add_argument("--min-chars", type=int, default=1500, help="skip stubs shorter than this")
    args = ap.parse_args()

    topics = json.loads(args.topics.read_text())
    today = dt.date.today().isoformat()
    seen: set[int] = set()
    manifest = {"retrieved": today, "licence": "CC BY-SA 4.0 (Wikipedia)", "articles": [],
                "failed_titles": [], "failed_categories": [], "skipped_stubs": []}

    with httpx.Client(headers=HEADERS, timeout=60) as client:
        for topic, spec in topics.items():
            titles = list(spec.get("articles", []))
            for cat in spec.get("categories", []):
                try:
                    members = category_members(client, cat, args.per_category)
                except Exception as e:  # noqa: BLE001
                    members = []
                    manifest["failed_categories"].append({"category": cat, "error": repr(e)})
                if not members:
                    manifest["failed_categories"].append({"category": cat, "error": "empty or missing"})
                titles += members
            (args.out / topic).mkdir(parents=True, exist_ok=True)
            n = 0
            for title in dict.fromkeys(titles):
                try:
                    art = fetch_article(client, title)
                except Exception as e:  # noqa: BLE001
                    manifest["failed_titles"].append({"title": title, "error": repr(e)})
                    continue
                if art is None:
                    manifest["failed_titles"].append({"title": title, "error": "missing"})
                    continue
                if art["pageid"] in seen:
                    continue
                if len(art["text"]) < args.min_chars:
                    manifest["skipped_stubs"].append(art["title"])
                    continue
                seen.add(art["pageid"])
                path = args.out / topic / f"{safe_name(art['title'])}.md"
                front = (f"---\ntitle: {json.dumps(art['title'])}\nurl: {art['url']}\n"
                         f"pageid: {art['pageid']}\nrevid: {art['revid']}\nretrieved: {today}\n"
                         f"licence: CC BY-SA 4.0\n---\n\n# {art['title']}\n\n")
                path.write_text(front + art["text"])
                manifest["articles"].append({"topic": topic, "title": art["title"],
                                             "path": str(path.relative_to(args.out)),
                                             "revid": art["revid"], "chars": len(art["text"])})
                n += 1
                time.sleep(0.2)
            print(f"{topic}: {n} articles", flush=True)

    (args.out / "manifest.json").write_text(json.dumps(manifest, indent=2))
    total = sum(a["chars"] for a in manifest["articles"])
    print(f"total {len(manifest['articles'])} articles, {total:,} chars; "
          f"{len(manifest['failed_titles'])} failed titles, "
          f"{len(manifest['failed_categories'])} failed categories, "
          f"{len(manifest['skipped_stubs'])} stubs skipped")


if __name__ == "__main__":
    main()
