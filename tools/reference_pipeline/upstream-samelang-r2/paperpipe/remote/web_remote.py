#!/usr/bin/env python3
"""Runs INSIDE a CCE session: fetch public github.com pages (no API) through the session proxy.

Usage: web_remote.py <urls.json> <out_dir> [--threads N]
Writes <out_dir>/<sha1(url)>.html and <out_dir>/index.json; retries 429/5xx with backoff.
"""
import concurrent.futures
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request

HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36", "Accept": "text/html,application/xhtml+xml", "Accept-Language": "en-US,en;q=0.8"}


def fetch(url, out_dir):
    name = hashlib.sha1(url.encode()).hexdigest() + ".html"
    path = os.path.join(out_dir, name)
    if os.path.exists(path):
        return {"url": url, "status": 200, "file": name, "cached": True}
    delay = 5
    t0 = time.time()
    last = None
    for attempt in range(1, 7):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=60) as r:
                body = r.read()
                final = r.geturl()
            tmp = path + ".tmp"
            with open(tmp, "wb") as f:
                f.write(body)
            os.replace(tmp, path)
            return {"url": url, "final_url": final, "status": 200, "file": name, "bytes": len(body), "attempts": attempt, "seconds": round(time.time() - t0, 2)}
        except urllib.error.HTTPError as e:
            last = e.code
            if e.code == 404:
                return {"url": url, "status": 404, "attempts": attempt}
            if e.code in (429, 500, 502, 503, 504) or e.code == 403:
                time.sleep(delay)
                delay = min(delay * 2, 120)
                continue
            return {"url": url, "status": e.code, "attempts": attempt}
        except Exception as e:  # network errors
            last = type(e).__name__
            time.sleep(delay)
            delay = min(delay * 2, 120)
    return {"url": url, "status": "failed", "last": last, "attempts": 6, "seconds": round(time.time() - t0, 2)}


def main():
    urls = json.load(open(sys.argv[1]))
    out_dir = sys.argv[2]
    threads = int(sys.argv[sys.argv.index("--threads") + 1]) if "--threads" in sys.argv else 4
    os.makedirs(out_dir, exist_ok=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as pool:
        rows = list(pool.map(lambda u: fetch(u, out_dir), urls))
    with open(os.path.join(out_dir, "index.json"), "w") as f:
        json.dump(rows, f)


if __name__ == "__main__":
    main()
