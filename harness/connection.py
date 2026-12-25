"""Resolve authorized model transport on the host."""
import os

def connection():
    # Never include headers, URLs or raw HTTP errors in the evidence.
    key = os.environ[os.environ.get("BENCH_KEY_ENV", "ANTHROPIC_API_KEY")]
    url = os.environ["ANTHROPIC_BASE_URL"].rstrip("/") + "/v1/messages"
    headers = {"anthropic-version": "2023-06-01", "x-api-key": key}
    for line in os.getenv("ANTHROPIC_CUSTOM_HEADERS", "").splitlines():
        if line.strip():
            k, v = line.split(":", 1)
            headers[k.strip()] = v.strip()
    return url, headers

