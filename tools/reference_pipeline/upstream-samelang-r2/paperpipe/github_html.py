"""Parse public github.com PR / issue pages (no API). Pages are fetched through the CCE proxy."""
from __future__ import annotations

import html as htmllib
import json
import re
from typing import Any

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"[ \t\r\f\v]+")


def _text(fragment: str) -> str:
    fragment = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</h\d>|</pre>|</tr>", "\n", fragment)
    out = htmllib.unescape(_TAG.sub("", fragment))
    lines = [_WS.sub(" ", line).strip() for line in out.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def _div_block(page: str, start: int) -> str:
    """Return the HTML of the element opened at `start`, balancing <div>/<td> tags."""
    m = re.match(r"<(div|td)\b", page[start:])
    if not m:
        return ""
    tag = m.group(1)
    depth = 0
    for t in re.finditer(rf"<(/?){tag}\b[^>]*>", page[start:]):
        depth += -1 if t.group(1) else 1
        if depth == 0:
            return page[start: start + t.end()]
    return page[start:]


def parse_pr(page: str, repo: str) -> dict[str, Any]:
    title = re.search(r"<title>(.*?)</title>", page, re.S)
    title_text = htmllib.unescape(title.group(1)).split(" by ")[0].strip() if title else ""
    title_text = re.sub(r"\s*·\s*Pull Request #\d+.*$", "", title_text)
    bodies = []
    for m in re.finditer(r'<(?:div|td)\b[^>]*class="[^"]*\bjs-comment-body\b[^"]*"', page):
        bodies.append(_text(_div_block(page, m.start())))
    authors = [htmllib.unescape(a) for a in re.findall(r'class="author[^"]*"[^>]*>([^<]+)</a>', page)]
    closing: list[int] = []
    i = page.find("may close these issues")
    if i >= 0:
        end = page.find("</form>", i)
        section = page[i: end if end > 0 else i + 20000]
        owner_repo = re.escape(repo)
        closing = sorted({int(n) for n in re.findall(rf'href="https://github\.com/{owner_repo}/issues/(\d+)"', section, re.I)})
    labels = sorted({htmllib.unescape(x).strip() for x in re.findall(r'class="[^"]*IssueLabel[^"]*"[^>]*>\s*([^<]{1,80})<', page)})
    merged = bool(re.search(r'State--merged|title="Status: Merged"', page))
    return {
        "title": title_text,
        "body": bodies[0] if bodies else "",
        "comments": [{"author": authors[i + 1] if i + 1 < len(authors) else "", "body": b} for i, b in enumerate(bodies[1:])],
        "closing_issues": closing,
        "labels": labels,
        "merged": merged,
    }


def parse_issue(page: str) -> dict[str, Any]:
    m = re.search(r'<script type="application/json" data-target="react-app\.embeddedData">(.*?)</script>', page, re.S)
    if m:
        try:
            data = json.loads(m.group(1))
            issue = data["payload"]["issueViewerRoute"]["data"]["repository"]["issue"]
            labels = [e["node"]["name"] for e in (issue.get("labels") or {}).get("edges", []) if e.get("node")]
            return {"title": issue.get("title") or "", "body": issue.get("body") or "", "labels": labels, "number": issue.get("number"), "is_pull_request": False, "comments": []}
        except (KeyError, TypeError, ValueError):
            pass
    # Classic markup fallback (and PR numbers that redirect to /pull/).
    title = re.search(r"<title>(.*?)</title>", page, re.S)
    is_pr = bool(re.search(r"·\s*Pull Request #\d+", title.group(1))) if title else False
    bodies = [_text(_div_block(page, x.start())) for x in re.finditer(r'<(?:div|td)\b[^>]*class="[^"]*\bjs-comment-body\b[^"]*"', page)]
    t = htmllib.unescape(title.group(1)) if title else ""
    t = re.sub(r"\s*·\s*(Issue|Pull Request) #\d+.*$", "", t)
    return {"title": t, "body": bodies[0] if bodies else "", "labels": [], "number": None, "is_pull_request": is_pr, "comments": [{"author": "", "body": b} for b in bodies[1:]]}
