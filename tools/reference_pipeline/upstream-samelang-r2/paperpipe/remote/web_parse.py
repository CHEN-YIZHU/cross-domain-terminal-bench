#!/usr/bin/env python3
"""Runs INSIDE a CCE session: parse the pages web_remote.py fetched, with paperpipe's own parser.

Usage: web_parse.py <pages_dir> <pr|issue> <owner/name> <out.json.gz>
`github_html.py` (paperpipe/github_html.py, uploaded next to this script) does the parsing, so the
result is what the parser produces on the batch host; only the parsed records (a few KB per page)
travel back instead of the raw HTML (about 300 KB per page). Output: {url: record} for every page
fetched with status 200; a page the parser rejects maps to {"parse_error": "..."}.
"""
import gzip
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from github_html import parse_issue, parse_pr  # noqa: E402


def main() -> None:
    pages, kind, repo, out = sys.argv[1:5]
    with open(os.path.join(pages, "index.json")) as f:
        rows = json.load(f)
    result = {}
    for row in rows:
        if row.get("status") != 200 or not row.get("file"):
            continue
        with open(os.path.join(pages, row["file"]), "rb") as f:
            page = f.read().decode("utf-8", "replace")
        try:
            result[row["url"]] = parse_pr(page, repo) if kind == "pr" else parse_issue(page)
        except Exception as error:  # recorded per page; the page then counts as unavailable
            result[row["url"]] = {"parse_error": f"{type(error).__name__}: {str(error)[:300]}"}
    with gzip.open(out, "wt") as f:
        json.dump(result, f)


if __name__ == "__main__":
    main()
