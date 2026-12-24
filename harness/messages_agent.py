"""Host-side Messages API agent. Only the public instruction and terminal results are sent."""
import asyncio
import base64
import gzip
import io
import json
import os
import shlex
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from harbor.agents.base import BaseAgent

SYSTEM = """You are a coding agent working in an offline Linux terminal. Complete the user's
task in /app. Use the terminal to inspect, implement and test. Each command starts a new
bash shell in /app. Files persist across commands. Only the specified submission will
be graded. Do not attempt to access grading infrastructure. Finish with a concise report."""
TOOL = dict(name="terminal", description="Run a bash command in the workspace (120s timeout).",
            input_schema={"type": "object", "properties": {"command": {"type": "string"}},
                          "required": ["command"], "additionalProperties": False})
MAX_TURNS = 64
V3_AGENT_BUDGET_SEC = 1740
MAX_TOKENS = int(os.environ.get("BENCH_MAX_TOKENS", "16384"))
# Capture file changes inside the workspace, never execute submitted code on the host.
SNAPSHOT = """import json, pathlib, base64, stat
data={}
for f in sorted(pathlib.Path('/app').rglob('*')):
    if f.is_symlink() or not stat.S_ISREG(f.stat().st_mode):
        continue
    if f.stat().st_size > 1024*1024:
        data[str(f)] = {'size': f.stat().st_size}
        continue
    raw=f.read_bytes()
    try: data[str(f)]=raw.decode('utf8')
    except UnicodeError: data[str(f)]={'base64':base64.b64encode(raw).decode()}
print(json.dumps(data))
"""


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


class ServiceStreamError(RuntimeError):
    def __init__(self, retryable):
        super().__init__("incomplete model stream")
        self.retryable = retryable


async def completion(client, url, headers, payload, log, turn):
    """Collect one complete Messages SSE response before executing any tool."""
    blocks, partial, usage = {}, {}, {}
    active = {}
    model = stop = None
    status = None
    try:
        async with client.stream("POST", url, headers=headers, json={**payload, "stream": True,
                "tool_choice": {"type":"auto", "disable_parallel_tool_use":True}}) as r:
            status = r.status_code
            if status != 200:
                raise RuntimeError("bad status")
            async for line in r.aiter_lines():
                if not line.startswith("data:") or line.endswith("[DONE]"):
                    continue
                item = json.loads(line[5:])
                event = item["type"]
                idx = item.get("index")
                if event == "error":
                    raise RuntimeError("service error")
                if event == "message_start":
                    model = item["message"]["model"]
                    usage.update(item["message"]["usage"])
                elif event == "content_block_start":
                    # A proxy can reuse a block index for consecutive calls.
                    # Allocate separate identities in arrival order even then.
                    active.pop(idx, None)
                    block = item["content_block"]
                    if block["type"] in ("tool_use", "text"):
                        active[idx] = len(blocks)
                        blocks[active[idx]] = block
                elif event == "content_block_stop":
                    active.pop(idx, None)
                elif event == "content_block_delta" and idx in active:
                    idx = active[idx]
                    delta = item["delta"]
                    if delta["type"] == "input_json_delta":
                        partial[idx] = partial.get(idx, "") + delta["partial_json"]
                    elif delta["type"] == "text_delta":
                        blocks[idx]["text"] = blocks[idx].get("text", "") + delta["text"]
                elif event == "message_delta":
                    usage.update(item.get("usage", {}))
                    stop = item["delta"].get("stop_reason") or stop
                elif event == "message_stop":
                    if not stop or not model or not usage.get("output_tokens"):
                        raise RuntimeError("incomplete metadata")
                    for i, raw in partial.items():
                        blocks[i]["input"] = json.loads(raw)
                    return model, usage, [blocks[k] for k in sorted(blocks)], stop
            raise RuntimeError("stream ended prematurely")
    except Exception as exc:
        log("service_error", turn=turn, kind=type(exc).__name__, status=status,
            model=model, stop=stop, partial_content=blocks, partial_inputs=partial,
            usage={k:v for k,v in usage.items() if type(v) is int and "tokens" in k})
        raise ServiceStreamError(
            status is None and isinstance(exc, (httpx.ReadError, httpx.ConnectError))
        ) from None


class Terminal(BaseAgent):
    @staticmethod
    def name():
        return "messages-terminal"

    def version(self):
        return "1.6" if os.getenv("BENCH_V3") == "1" else "1.4"

    async def setup(self, environment):
        if not self.model_name:
            raise ValueError("Specify the exact model ID")
        connection()

    async def run(self, instruction, environment, context):
        start = time.monotonic()
        v3 = os.getenv("BENCH_V3") == "1"
        deadline = asyncio.get_running_loop().time() + V3_AGENT_BUDGET_SEC if v3 else None
        self.logs_dir.mkdir(exist_ok=True, parents=True)
        trace = self.logs_dir / "observable.jsonl"

        def log(event, **data):
            with trace.open("a", encoding="utf8") as f:
                print(json.dumps(dict(event=event, utc=datetime.now(timezone.utc).isoformat(),
                                      seconds=round(time.monotonic()-start, 3), **data),
                                 ensure_ascii=False), file=f)

        files = {}

        async def snapshot():
            if v3:
                source = (Path(__file__).parent / "v3/snapshot.py").read_text()
                r = await environment.exec("python3 -ISB -c " + shlex.quote(source), timeout_sec=30)
                if r.return_code:
                    raise RuntimeError("workspace snapshot failed")
                receipt = json.loads(r.stdout)
                size = receipt["compressed_size"]
                if type(size) is not int or not 0 < size <= 32 * 1024**2:
                    raise RuntimeError("invalid snapshot size")
                if receipt["inline"] is not None:
                    data = base64.b64decode(receipt["inline"], validate=True)
                else:
                    chunks = []
                    for offset in range(0, size, 96 * 1024):
                        # Fixed-size reads stay well under the RLE output ceiling.
                        read = (
                            "import base64; f=open('/tmp/takehome-trace-latest.json.gz','rb'); "
                            f"f.seek({offset}); print(base64.b64encode(f.read(98304)).decode())"
                        )
                        part = await environment.exec("python3 -ISB -c " + shlex.quote(read), timeout_sec=30)
                        if part.return_code:
                            raise RuntimeError("snapshot chunk failed")
                        chunks.append(base64.b64decode(part.stdout.strip(), validate=True))
                    data = b"".join(chunks)
                if len(data) != size:
                    raise RuntimeError("incomplete snapshot")
                with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
                    payload = stream.read(64 * 1024**2 + 1)
                if len(payload) > 64 * 1024**2:
                    raise RuntimeError("snapshot exceeds trace limit")
                log("files", **json.loads(payload))
                return
            r = await environment.exec("python3 -ISB -c " + shlex.quote(SNAPSHOT), timeout_sec=30)
            if r.return_code:
                raise RuntimeError("workspace snapshot failed")
            now = json.loads(r.stdout)
            changes = {p: now.get(p) for p in sorted(files.keys() | now.keys())
                       if files.get(p) != now.get(p)}
            files.clear()
            files.update(now)
            log("files", changes=changes)

        url, headers = connection()
        messages = [dict(role="user", content=instruction)]
        model = self.model_name
        served_model = {"deepseek-v4.1-flash":"deepseek-v4.1-flash-1017"}.get(model,model)
        params = dict(model=model, max_tokens=MAX_TOKENS, tools=[TOOL], system=SYSTEM)
        log("start", **params, served_model=served_model, instruction=instruction,
            max_turns=MAX_TURNS, version=self.version(),
            wall_budget_sec=V3_AGENT_BUDGET_SEC if v3 else None)
        await snapshot()
        context.n_input_tokens = context.n_cache_tokens = context.n_output_tokens = 0
        calls = 0
        limits = httpx.Limits(max_keepalive_connections=0) if v3 else httpx.Limits()
        async with httpx.AsyncClient(timeout=300, trust_env=False, limits=limits) as client:
            for turn in range(1, MAX_TURNS + 1):
                try:
                    async with asyncio.timeout_at(deadline):
                        for attempt in range(2 if v3 else 1):
                            try:
                                served, usage, content, stop = await completion(
                                    client, url, headers, {**params, "messages": messages}, log, turn
                                )
                                break
                            except ServiceStreamError as exc:
                                if not v3 or attempt or not exc.retryable:
                                    raise
                                log("service_retry", turn=turn, reason="transport closed before response headers")
                                await asyncio.sleep(1)
                except TimeoutError:
                    stop = "wall_budget"
                    break
                counts = {k: v for k,v in usage.items() if type(v) is int and "tokens" in k}
                log("assistant", turn=turn, model=served, usage=counts, content=content, stop=stop)
                if served != served_model:
                    raise RuntimeError("unexpected model ID")
                cache = counts.get("cache_read_input_tokens", 0)
                context.n_input_tokens += counts["input_tokens"] + cache + counts.get("cache_creation_input_tokens", 0)
                context.n_cache_tokens += cache
                context.n_output_tokens += counts["output_tokens"]
                # Only public text and tool calls enter the visible transcript.
                messages.append(dict(role="assistant", content=content))
                results = []
                if deadline is not None and any(b["type"] == "tool_use" for b in content):
                    # Leave enough time for the existing command and file snapshot.
                    if deadline - asyncio.get_running_loop().time() < (
                        35 + 120 * sum(b["type"] == "tool_use" for b in content)
                    ):
                        stop = "wall_budget"
                        break
                for b in content:
                    if b["type"] != "tool_use":
                        continue
                    calls += 1
                    command = b["input"].get("command")
                    if b["name"] != TOOL["name"] or type(command) is not str:
                        res = {"error": "Expected a terminal command string"}
                    else:
                        try:
                            r = await environment.exec(command, timeout_sec=120)
                            res = dict(exit=r.return_code, stdout=r.stdout, stderr=r.stderr)
                        except asyncio.TimeoutError:
                            res = {"error": "command timed out after 120s"}
                    log("terminal", turn=turn, tool_use_id=b["id"], result=res)
                    await snapshot()
                    results.append(dict(type="tool_result", tool_use_id=b["id"],
                                        content=json.dumps(res, ensure_ascii=False)))
                if results:
                    messages.append(dict(role="user", content=results))
                    continue
                if stop not in ("end_turn", "stop_sequence", "max_tokens") or not content:
                    raise RuntimeError("unexpected empty response or stop reason")
                break
            else:
                stop = "turn_limit"
            context.metadata = dict(turns=turn, tool_calls=calls, stop=stop, model=model)
            log("finish", **context.metadata, input_tokens=context.n_input_tokens,
                output_tokens=context.n_output_tokens, cache_read=context.n_cache_tokens,
                cost_usd=None, cost_reason="service supplied no billing amount")
