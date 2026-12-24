"""Model client: one logical request = at most 201 attempts (1 s apart) on temporary errors.

Each logical request lives in its own directory; a completed response is reused forever and a
changed input must use a new directory. No SDK retries are layered on top.
"""
from __future__ import annotations

import asyncio
import pathlib
import time
from typing import Any

from .common import config, env_file, objhash, read, save

TEMPORARY_STATUS = {408, 429}


def _credentials() -> tuple[str, str]:
    env = env_file(config()["model_env"])
    key = env.get("OPENAI_API_KEY") or env["LLM_API_KEY"]
    base = env.get("OPENAI_BASE_URL") or env["LLM_BASE_URL"]
    return key, base


def _temporary(error: Exception) -> tuple[bool, Any]:
    import openai  # type: ignore

    status = getattr(error, "status_code", None)
    temporary = isinstance(error, (openai.APIConnectionError, openai.APITimeoutError)) or status in TEMPORARY_STATUS or (isinstance(status, int) and 500 <= status <= 599)
    return temporary, status


async def complete(messages: list[dict[str, Any]], folder: pathlib.Path, *, schema: dict | None = None, schema_name: str = "response", purpose: str, independent_id: str | None = None) -> dict[str, Any]:
    import openai  # type: ignore

    cfg = config()
    folder.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {"model": cfg["model"], "messages": messages, "reasoning_effort": cfg.get("model_reasoning_effort", "max")}
    if schema:
        payload["response_format"] = {"type": "json_schema", "json_schema": {"name": schema_name, "strict": True, "schema": schema}}
    binding = objhash({"payload": payload, "independent_id": independent_id, "purpose": purpose})
    request = folder / "request.json"
    if request.exists() and read(request)["logical_binding"] != binding:
        # A changed input is a different logical request: it gets its own directory, keyed by
        # the input hash, and never reuses the other request's attempts or response.
        folder = folder.with_name(f"{folder.name}.{binding[:12]}")
        folder.mkdir(parents=True, exist_ok=True)
        request = folder / "request.json"
    response, attempts = folder / "response.json", folder / "attempts.json"
    if request.exists():
        if read(request)["logical_binding"] != binding:
            raise ValueError(f"logical request directory holds another input: {folder}")
    else:
        save(request, {"logical_binding": binding, "payload": payload, "purpose": purpose, "independent_id": independent_id, "at": time.time(), "policy": {"temporary_retries": 200, "attempts": 201, "interval_seconds": 1, "sdk_retries": 0}})
    if response.exists():
        value = read(response)
        if value["logical_binding"] != binding:
            raise ValueError(f"response binding mismatch in {folder}")
        return value["response"]
    done = read(attempts, {"attempts": 0})["attempts"]
    if done >= 201:
        # The 201 attempts of an earlier run were used up (that run's stage failed on the last error). A stage
        # retried later is a new logical request with its own budget; keeping the old count made every later
        # retry fail at once with "logical model retry budget exhausted" (2026-11-24: 5 mappings of
        # q-d62619c603345e79e195f83c, exhausted in the 11-22 connection outage, failed 65 times in 0.1 s each).
        attempts.rename(folder / f"attempts-exhausted-{time.time_ns()}.json")
        done = 0
    key, base = _credentials()
    started = time.time()
    # Process-wide limit on in-flight model requests (paperpipe/limiter.py).
    from .limiter import LIMITER

    await LIMITER.acquire_async("batch")
    try:
        return await _complete_locked(openai, payload, binding, folder, attempts, response, done, key, base, started)
    finally:
        LIMITER.release()


_CLIENTS: dict[int, Any] = {}


def _client(openai, key: str, base: str):
    """One client (one keep-alive connection pool) per event loop.

    Until 2026-11-15 every request opened its own client and TCP connection; with hundreds of
    requests in flight the gateway accepted ~150 connections and the rest failed with
    APIConnectionError, retrying every second. Connect / write / pool waits are short; a read may
    take long (reasoning "max" on large patches) but not forever.
    """
    import httpx  # type: ignore

    loop = asyncio.get_running_loop()
    client = _CLIENTS.get(id(loop))
    if client is None or getattr(client, "_paperpipe_loop", None) is not loop:
        cfg = config()
        timeout = httpx.Timeout(float(cfg.get("model_read_timeout", 900)), connect=30.0, write=60.0, pool=600.0)
        limits = httpx.Limits(max_connections=int(cfg.get("model_connections_per_loop", 64)), max_keepalive_connections=int(cfg.get("model_connections_per_loop", 64)))
        client = openai.AsyncOpenAI(api_key=key, base_url=base, max_retries=0, timeout=timeout, default_headers={"x-api-key": key},
                                    http_client=openai.DefaultAsyncHttpxClient(trust_env=False, timeout=timeout, limits=limits))
        client._paperpipe_loop = loop
        _CLIENTS[id(loop)] = client
    return client


async def _complete_locked(openai, payload, binding, folder, attempts, response, done, key, base, started):
    from .limiter import LIMITER

    client = _client(openai, key, base)
    for n in range(done + 1, 202):
        save(attempts, {"attempts": n, "logical_binding": binding, "at": time.time()})
        attempt_started = time.time()
        try:
            result = await client.chat.completions.create(**payload)
        except Exception as error:  # classified below
            temporary, status = _temporary(error)
            congested = isinstance(error, (openai.APIConnectionError, openai.APITimeoutError))
            LIMITER.failure(congested)
            # `cause`: the transport error under the SDK's (ConnectTimeout / ReadTimeout /
            # PoolTimeout / RemoteProtocolError ...), which the SDK message does not tell.
            cause = error.__cause__ or error.__context__
            save(folder / f"error-{n}.json", {"type": type(error).__name__, "cause": type(cause).__name__ if cause else None, "status": status,
                                             "temporary": temporary, "attempt_started": attempt_started, "at": time.time(), "message": str(error)[:300]})
            if not temporary or n == 201:
                raise
            await asyncio.sleep(1)
            continue
        LIMITER.success()
        value = result.model_dump(mode="json")
        save(response, {"logical_binding": binding, "response": value, "started_at": started, "finished_at": time.time()})
        return value
    raise RuntimeError("logical model retry budget exhausted")


def run(coro):
    """`asyncio.run` for stage code that calls the model: closes this loop's shared client after."""
    async def main():
        try:
            return await coro
        finally:
            client = _CLIENTS.pop(id(asyncio.get_running_loop()), None)
            if client is not None:
                try:
                    await client.close()
                except Exception:  # closing is best effort
                    pass

    return asyncio.run(main())


def content(response: dict[str, Any]) -> str:
    return response["choices"][0]["message"]["content"] or ""


async def complete_json(messages: list[dict[str, Any]], folder: pathlib.Path, *, schema: dict, schema_name: str, purpose: str,
                        independent_id: str | None = None, samples: int = 3) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """A schema-constrained request whose content must parse as a JSON object.

    The gateway occasionally returns content that is not valid JSON (runaway or cut-off output,
    seen 2026-11-14). That sample is kept and a fresh independent sample is requested, up to
    `samples` in total. Returns (parsed or None, info); None means every sample was unusable and
    the caller treats the item as not accepted.
    """
    import json

    errors = []
    for k in range(samples):
        sub = folder if k == 0 else folder.with_name(f"{folder.name}.resample-{k}")
        sid = independent_id if k == 0 else f"{independent_id or ''}#resample-{k}"
        response = await complete(messages, sub, schema=schema, schema_name=schema_name, purpose=purpose, independent_id=sid)
        text = content(response)
        try:
            value = json.loads(text)
            if not isinstance(value, dict):
                raise ValueError("not a JSON object")
            missing = [key for key in schema.get("required", []) if key not in value]
            if missing:
                raise ValueError(f"missing keys {missing}")
            return value, {"samples": k + 1, "invalid": errors}
        except ValueError as error:
            errors.append({"folder": sub.name, "error": str(error)[:200], "chars": len(text)})
    return None, {"samples": samples, "invalid": errors}
