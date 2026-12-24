"""CCE (RLE `hb-cce-aboard`) sessions with a durable ledger and host-wide slots.

Rules: a session create whose outcome is unknown is recorded and never replayed; every
session is stopped in `__exit__`; credentials are read from files and never logged.
"""
from __future__ import annotations

import base64
import asyncio
import fcntl
import json
import logging
import os
import pathlib
import random
import socket
import shlex
import sys
import tempfile
import time
import uuid
from typing import Any

from .common import ROOT, config, env_file, save


class CCEError(RuntimeError):
    pass


class CCEUnknown(CCEError):
    """The remote outcome is unknown; reconcile before any replay."""


class CCEExpired(CCEUnknown):
    """The session reached the lifetime it was created with (`minutes`): no crash, no OOM.

    Seen 2026-11-15: sessions created with an 8-hour lifetime that ran a long loop (migration
    shards, QC execution queues) were stopped by CCE at 8.0 h and counted as out-of-memory losses.
    The message deliberately does not contain the "session lost" markers.
    """


_ENV_LOCK = __import__("threading").Lock()
_ENV_SHARED: tuple[str, Any, dict[str, Any]] | None = None


def _is_pre_connect_dns_error(text: str) -> bool:
    return "Temporary failure in name resolution" in text or "NameResolutionError" in text or "Failed to resolve" in text


def _environment():
    global _ENV_SHARED
    day = time.strftime("%Y%m%d")
    with _ENV_LOCK:
        if _ENV_SHARED is not None and _ENV_SHARED[0] == day:
            return _ENV_SHARED[1], _ENV_SHARED[2]
        cfg = config()
        if cfg["rle_sdk"] not in sys.path:
            sys.path.insert(0, cfg["rle_sdk"])
        from rle_open_sdk.sdk import Environment  # type: ignore

        infra = json.loads(pathlib.Path(cfg["cce_infrastructure"]).read_text())
        key = env_file(infra["rle_env"])["RLE_API_KEY"]
        log_dir = ROOT / "logs" / "rle-sdk"
        log_dir.mkdir(parents=True, exist_ok=True)
        # Reuse one SDK instance per day so SdkLogger's FileHandler is not leaked on every session.
        if _ENV_SHARED is not None:
            old_logger = getattr(getattr(_ENV_SHARED[1], "logger", None), "logger", None)
            for h in list(getattr(old_logger, "handlers", ())):
                try:
                    old_logger.removeHandler(h)
                    h.close()
                except Exception:
                    pass
        env = Environment(api_key=key, tool_type=infra["rle_tool_type"], env="prod", log_file=str(log_dir / f"sdk-{day}.log"), log_level=logging.WARNING)
        _ENV_SHARED = (day, env, infra)
        return env, infra


class Slots:
    """At most `n` live sessions across all processes of this batch (flock files)."""

    def __init__(self, name: str, n: int):
        self.root = ROOT / "resources" / "slots" / name
        self.root.mkdir(parents=True, exist_ok=True)
        self.n = n
        self.handle = None

    def try_acquire(self) -> int | None:
        """One pass over the slot files from a random start; the slot index, or None if all are held."""
        start = random.randrange(self.n) if self.n else 0
        for k in range(self.n):
            i = (start + k) % self.n
            f = (self.root / f"{i}.lock").open("a")
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                f.close()
                continue
            self.handle = f
            return i
        return None

    def acquire(self, poll: float = 1.0) -> int:
        """Block until a slot is free. The wait between passes grows to `poll` x 10 with jitter:
        with hundreds of waiters every pass opens every slot file (seen 2026-11-15: ~1,000
        waiting threads re-scanning 256 files every 0.2 s starved the drive's main loop)."""
        delay = poll
        while True:
            got = self.try_acquire()
            if got is not None:
                return got
            time.sleep(delay * random.uniform(0.5, 1.5))
            delay = min(delay * 1.5, poll * 10)

    async def acquire_async(self, poll: float = 0.5) -> int:
        """`acquire` for coroutines: waits with asyncio.sleep, so a waiting request holds no thread."""
        delay = poll
        while True:
            got = self.try_acquire()
            if got is not None:
                return got
            await asyncio.sleep(delay * random.uniform(0.5, 1.5))
            delay = min(delay * 1.5, poll * 10)

    def release(self) -> None:
        if self.handle is not None:
            self.handle.close()
            self.handle = None


def _is_dns_transient(err_or_resp: Any) -> bool:
    s = str(err_or_resp)
    return any(k in s for k in ("NameResolutionError", "Temporary failure in name resolution", "Failed to resolve 'rlenv.baidu-int.com'", "gaierror"))


class Session:
    def __init__(self, purpose: str, image: str, cpu: int, memory_gib: int, minutes: int = 240, slot_pool: str = "cce"):
        self.purpose = purpose
        self.image = image
        self.cpu = cpu
        self.memory = memory_gib
        self.minutes = minutes
        self.ident = f"{purpose}-{uuid.uuid4().hex[:12]}"
        self.ledger = ROOT / "resources" / "cce-ledger" / f"{self.ident}.json"
        cfg = config()
        self.slots = Slots(slot_pool, int(cfg["cce_slots"].get(slot_pool, cfg["cce_slots"]["cce"])))
        self.sid: str | None = None
        self.env = None
        self.created: float | None = None  # when the create request was sent (lifetime upper bound)

    def __enter__(self) -> "Session":
        self.slots.acquire()
        self.env, infra = _environment()
        proxy = infra["rle_proxy"]
        cenv = {k: proxy for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")}
        cenv["NO_PROXY"] = cenv["no_proxy"] = "localhost,127.0.0.1,.baidu-int.com,.baidubce.com"
        save(self.ledger, {"state": "creating", "purpose": self.purpose, "image": self.image, "cpu": self.cpu, "memory_gib": self.memory, "at": time.time()})
        started = time.time()
        result = None
        for _att in range(8):
            try:
                result = self.env.create_image_session(image_path=self.image, cpu_cores=self.cpu, memory=self.memory, container_env=cenv, session_timeout=self.minutes, timeout=900)
                break
            except Exception as error:  # pure local DNS failure never sent a packet; safe to retry!
                if _att < 7 and _is_dns_transient(error):
                    time.sleep(min(30, 2 * (_att + 1)))
                    continue
                save(self.ledger, {"state": "create_unknown", "purpose": self.purpose, "image": self.image, "error": str(error)[-800:], "at": time.time()})
                self.slots.release()
                raise CCEUnknown(f"CCE create outcome unknown: {str(error)[-300:]}") from error
        self.sid = result["session_id"]
        self.created = started
        save(self.ledger, {"state": "active", "session_id": self.sid, "purpose": self.purpose, "image": self.image, "cpu": self.cpu, "memory_gib": self.memory,
                           "created_seconds": round(time.time() - started, 2), "pid": os.getpid(), "host": socket.gethostname(), "at": time.time()})
        return self

    def __exit__(self, *exc) -> None:
        try:
            if self.sid is not None:
                try:
                    self.env.session_stop(self.sid)
                    save(self.ledger, {"state": "stopped", "session_id": self.sid, "purpose": self.purpose, "at": time.time()})
                except Exception as error:
                    save(self.ledger, {"state": "stop_unknown", "session_id": self.sid, "purpose": self.purpose, "error": str(error)[-500:], "at": time.time()})
        finally:
            self.slots.release()

    # --- lifetime -------------------------------------------------------------------------
    def age(self) -> float:
        return time.time() - self.created if self.created else 0.0

    def remaining(self) -> float:
        """Seconds until CCE stops this session (its lifetime counts from the create request)."""
        return self.minutes * 60 - self.age()

    def _lost(self, error: "CCEUnknown") -> "CCEUnknown":
        """An exec / copy that fails because the session is gone near the end of its lifetime is
        the lifetime, not a crash: report it as `CCEExpired`."""
        if self.created and self.remaining() < 600 and session_lost(error):
            return CCEExpired(f"CCE session reached its {self.minutes}-minute lifetime (age {self.age() / 60:.0f} min)")
        return error

    # --- commands -------------------------------------------------------------------------
    DIRECT_MAX = 300  # commands allowed to run longer than this run as a detached job
    OUT_CAP = 900_000  # bytes of stdout read back from a job (exec output is capped near 1 MiB)
    ERR_CAP = 200_000

    def run(self, command: str, timeout: int = 1800) -> dict[str, Any]:
        if timeout <= self.DIRECT_MAX:
            return self._run_direct(command, timeout)
        return self._run_job(command, timeout)

    def _run_job(self, command: str, timeout: int) -> dict[str, Any]:
        """Run a long command detached in the session; every exec call here returns within ~30 s.

        Until 2026-11-14 one exec call stayed open for the whole command (up to hours) and such
        calls were cut off mid-run (exec 500); the SDK then retried the whole command. Now the
        command runs in its own process group with stdout, stderr and exit status in files, the
        launch is idempotent, and a failed poll is simply repeated. Same result shape as
        `_run_direct`; a command past `timeout` is killed and reported with rc 124.
        """
        started = time.time()
        job = f"/tmp/__pp_job_{uuid.uuid4().hex[:12]}"
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False, encoding="utf-8", errors="surrogateescape") as f:
            f.write(command + "\n")
            local = f.name
        try:
            self.put(local, f"{job}.cmd")
        finally:
            pathlib.Path(local).unlink(missing_ok=True)
        wait = (f"i=0; while [ $i -lt 25 ] && [ ! -e {job}.rc ]; do sleep 1; i=$((i+1)); done; "
                f"if [ -e {job}.rc ]; then echo \"DONE $(cat {job}.rc) $(wc -c < {job}.out) $(wc -c < {job}.err)\"; else echo RUNNING; fi")
        launch = (f"if [ ! -e {job}.started ]; then : > {job}.started; "
                  f"printf '%s\\n' 'echo $$ > {job}.pid' 'sh {job}.cmd > {job}.out 2> {job}.err; echo $? > {job}.rc.tmp; mv {job}.rc.tmp {job}.rc' > {job}.run; "
                  f"if command -v setsid >/dev/null 2>&1; then setsid sh {job}.run < /dev/null > /dev/null 2>&1 & "
                  f"else nohup sh {job}.run < /dev/null > /dev/null 2>&1 & fi; fi; {wait}")
        command_for_poll = launch
        failures = 0
        while True:
            try:
                state = self._run_direct(command_for_poll, 120)["stdout"].strip().splitlines()
                failures = 0
            except CCEUnknown as error:
                if isinstance(error, CCEExpired) or "session not running" in str(error):
                    raise
                failures += 1
                if failures >= 6:
                    raise
                time.sleep(10)
                continue
            command_for_poll = wait
            last = state[-1] if state else ""
            if last.startswith("DONE"):
                _, rc, out_size, err_size = (last.split() + ["0", "0", "0"])[:4]
                return self._job_result(job, int(rc), int(out_size), int(err_size), started)
            if time.time() - started > timeout:
                # dash's builtin kill cannot signal a process group: use kill(1) / pkill for that.
                group_kill = ("for sig in TERM KILL; do /bin/kill -$sig -- -$p 2>/dev/null || /usr/bin/kill -$sig -- -$p 2>/dev/null "
                              "|| pkill -$sig -g $p 2>/dev/null || kill -$sig $p 2>/dev/null; [ $sig = TERM ] && sleep 5; done")
                self._run_direct(f"p=$(cat {job}.pid 2>/dev/null); if [ -n \"$p\" ]; then {group_kill}; fi; true", 60)
                result = self._job_result(job, 124, None, None, started)
                result["stderr"] += f"\n[paperpipe] command killed after {timeout} s"
                return result

    def _job_result(self, job: str, rc: int, out_size: int | None, err_size: int | None, started: float) -> dict[str, Any]:
        if out_size is None:
            sizes = self._run_direct(f"echo $(wc -c < {job}.out 2>/dev/null || echo 0) $(wc -c < {job}.err 2>/dev/null || echo 0)", 60)["stdout"].split()
            out_size, err_size = (int(x) for x in (sizes + ["0", "0"])[:2])
        truncated = out_size > self.OUT_CAP
        if truncated:
            half = self.OUT_CAP // 2
            out = self._run_direct(f"head -c {half} {job}.out", 120)["stdout"] + "\n[output shortened]\n" + self._run_direct(f"tail -c {half} {job}.out", 120)["stdout"]
        else:
            out = self._run_direct(f"cat {job}.out", 120)["stdout"] if out_size else ""
        err = self._run_direct(f"tail -c {self.ERR_CAP} {job}.err", 120)["stdout"] if err_size else ""
        try:
            self._run_direct(f"rm -f {job}.cmd {job}.run {job}.out {job}.err {job}.rc {job}.pid {job}.started", 60)
        except CCEUnknown:
            pass
        return {"rc": rc, "stdout": out, "stderr": err, "truncated": truncated or (err_size or 0) > self.ERR_CAP, "seconds": round(time.time() - started, 2)}

    def _run_direct(self, command: str, timeout: int = 1800) -> dict[str, Any]:
        started = time.time()
        response = None
        for attempt in range(8):
            try:
                response = self.env.exec(self.sid, command=command, timeout=timeout)
            except Exception as error:
                if attempt < 7 and (_is_dns_transient(error) or any(k in str(error) for k in ("Connection aborted", "RemoteDisconnected"))):
                    time.sleep(min(30, 3 * (attempt + 1)))
                    continue
                raise self._lost(CCEUnknown(f"exec outcome unknown: {str(error)[-300:]}")) from error
            data = (response or {}).get("data") or {}
            if (response or {}).get("status") == "success" and "return_code" in data:
                break
            if attempt < 7 and (_is_dns_transient(response) or any(k in str(response) for k in ("Connection aborted", "RemoteDisconnected"))):
                time.sleep(min(30, 3 * (attempt + 1)))
                continue
            raise self._lost(CCEUnknown(f"exec returned no process receipt: {str(response)[-300:]}"))
        return {"rc": data.get("return_code"), "stdout": data.get("stdout") or "", "stderr": data.get("stderr") or "", "truncated": bool(data.get("truncated")), "seconds": round(time.time() - started, 2)}

    def check(self, command: str, timeout: int = 1800) -> str:
        result = self.run(command, timeout)
        if result["rc"] != 0:
            raise CCEError(f"remote command failed rc={result['rc']}: {result['stderr'][-600:] or result['stdout'][-600:]}")
        return result["stdout"]

    def put(self, local: str | pathlib.Path, remote: str, timeout: int = 600) -> None:
        for _att in range(6):
            try:
                self.env.copyin(self.sid, str(local), remote, timeout=timeout)
                break
            except Exception as error:
                if _att < 5 and _is_dns_transient(error):
                    time.sleep(min(25, 3 * (_att + 1)))
                    continue
                raise self._lost(CCEUnknown(f"copyin outcome unknown: {str(error)[-300:]}")) from error
        size = pathlib.Path(local).stat().st_size
        # The size read right after the copy is sometimes short (2026-11-15: 4 of 266 environment
        # agent runs ended on "copyin size mismatch"): look again after a pause, then copy once more.
        for check in range(4):
            got = self._run_direct(f"stat -c %s {shlex.quote(remote)}", 60)["stdout"].strip()
            if got == str(size):
                return
            if check == 1:
                try:
                    self.env.copyin(self.sid, str(local), remote, timeout=timeout)
                except Exception as error:
                    raise self._lost(CCEUnknown(f"copyin outcome unknown: {str(error)[-300:]}")) from error
            else:
                time.sleep(3)
        raise CCEError(f"copyin size mismatch for {remote}: {got} != {size}")

    def get_bytes(self, remote: str, chunk: int = 512 * 1024, timeout: int = 600) -> bytes:
        """Read a remote file through base64 chunks (exec stdout is capped near 1 MiB)."""
        last_err = None
        for attempt in range(3):
            snap = f"/tmp/__pp_read_{uuid.uuid4().hex[:10]}"
            stat = self._run_direct(f"cp -f {shlex.quote(remote)} {snap} && stat -c %s {snap}", 60)
            if stat["rc"] != 0:
                self._run_direct(f"rm -f {snap}", 30)
                raise CCEError(f"remote file missing: {remote}: {stat['stderr'][-300:]}")
            try:
                size = int(stat["stdout"].strip().splitlines()[-1])
                parts = []
                for offset in range(0, size, chunk):
                    result = self._run_direct(f"dd if={snap} bs=1 skip={offset} count={chunk} status=none 2>/dev/null | base64 -w0", min(timeout, self.DIRECT_MAX))
                    if result["rc"] != 0 or result["truncated"]:
                        raise CCEError(f"chunk read failed for {remote} at {offset}: rc={result['rc']} truncated={result['truncated']}")
                    parts.append(base64.b64decode(result["stdout"].strip()))
                data = b"".join(parts)
                if len(data) == size:
                    return data
                last_err = CCEError(f"download size mismatch for {remote}: {len(data)} != {size}")
            finally:
                try:
                    self._run_direct(f"rm -f {snap}", 30)
                except Exception:
                    pass
            time.sleep(1 + attempt)
        raise last_err

    def get_json(self, remote: str) -> Any:
        return json.loads(self.get_bytes(remote).decode())


def reap(max_age_hours: float = 24.0) -> list[dict[str, Any]]:
    """Stop sessions whose owning process on this host is gone (ledger state `active`).

    Only ledger entries written in the last `max_age_hours` are read (sessions expire after at
    most 8 hours) and they are read and stopped in parallel: the ledger holds tens of thousands
    of files and a serial pass over PFS took more than ten minutes (2026-11-15).
    """
    import concurrent.futures

    from .common import mtimes

    paths = list((ROOT / "resources" / "cce-ledger").glob("*.json"))
    cutoff = (time.time() - max_age_hours * 3600) * 1e9
    recent = [p for p, m in mtimes(paths).items() if m and m >= cutoff]
    host = socket.gethostname()
    env_box: dict[str, Any] = {}
    lock = __import__("threading").Lock()

    def one(path: pathlib.Path) -> dict[str, Any] | None:
        try:
            entry = json.loads(path.read_text())
        except (OSError, ValueError):
            return None
        if entry.get("state") != "active" or entry.get("host") != host:
            return None
        pid = entry.get("pid")
        if pid is not None and pathlib.Path(f"/proc/{pid}").exists():
            return None
        with lock:
            if "env" not in env_box:
                env_box["env"], _ = _environment()
        try:
            env_box["env"].session_stop(entry["session_id"])
            save(path, {**entry, "state": "stopped", "reaped": True, "at": time.time()})
            return {"ledger": path.name, "session_id": entry["session_id"], "purpose": entry.get("purpose")}
        except Exception as error:
            save(path, {**entry, "state": "stop_unknown", "reaped": True, "error": str(error)[-300:], "at": time.time()})
            return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=32) as pool:
        return [r for r in pool.map(one, recent) if r]


SESSION_LOST = ("session not running", "status_code:500")


def session_lost(error: BaseException) -> bool:
    """The session is gone (or its exec endpoint keeps failing): the work in it is lost."""
    return isinstance(error, CCEUnknown) and not isinstance(error, CCEExpired) and any(m in str(error) for m in SESSION_LOST)
