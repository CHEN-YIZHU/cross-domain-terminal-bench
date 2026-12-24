"""Base images on registries the batch cannot read (no credential on D1, e.g. `ccr-2y3xupwh`): a CCE
session of the image is published into the batch's own CCR2 repository through the RLE snapshot
service (the way full100 published its task images), and the copy is pinned by digest with the CCR2
credential. The session is created without any container environment, so the copy's configuration
holds only the image's own variables; it is checked for credential-like names before use.

State per source image: resources/mirrors/<key>.json (request, receipt, result); one process at a
time per image (resources/mirrors/<key>.lock). A submission whose outcome is unknown is reconciled
against the registry before it is submitted again.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import socket
import subprocess
import time
from typing import Any
from urllib.parse import urljoin, urlparse

from .common import ROOT, config, read, save

PUBLIC_HOST = "ccr-29e67cht-pub.cnc.bj.baidubce.com"
DEFAULT_REPOSITORY = "swe-agent-dev/swe-seed-mechanism-transfer-20261120-samelang-r2"
SENSITIVE = re.compile(r"(KEY|TOKEN|SECRET|PASSW|CREDENTIAL|COOKIE|_AK$|_SK$|^ENV_HOST_|^DATAENG_|^INFRA_|^AMU_|^RLE_)", re.I)
HARMLESS = {"GPG_KEY", "PYTHON_GPG_KEY", "NODE_GPG_KEYS", "RUBY_GPG_KEY"}  # release-signing key fingerprints of official images


class MirrorError(RuntimeError):
    pass


def owned(image: str) -> bool:
    """Registries the batch credential can read (CCR2)."""
    return image.split("/", 1)[0].startswith("ccr-29e67cht-")


def _key(image: str) -> str:
    return hashlib.sha256(image.encode()).hexdigest()[:16]


def _tag(image: str) -> str:
    repo, _, tag = image.split("/", 1)[1].rpartition(":")
    base = re.sub(r"[^A-Za-z0-9_.-]+", "-", repo.split("/")[-1] + "--" + tag).strip("-.")
    return (base[:110] + "-" + _key(image)[:10]).lstrip(".-")


def _infra() -> dict[str, Any]:
    return json.loads(open(config()["cce_infrastructure"]).read())


def skopeo_digest(ref: str, attempts: int = 4) -> tuple[str | None, str]:
    """Manifest digest of `ref` with Registry v2 HTTP API first, falling back to skopeo inspect."""
    try:
        from paperpipe.prebuilt_delivery import HOST, Registry
        host, _, rest = ref.partition("/")
        if host == HOST:
            repo, version = rest.rsplit(":", 1)
            _, dig = Registry(repo, push=False).get_manifest(version)
            if dig and dig.startswith("sha256:"):
                return dig, ""
    except Exception:  # noqa: BLE001
        pass
    auth = config().get("registry_auth_file")
    base = ["skopeo", "inspect"] + (["--authfile", auth] if auth else [])
    error = ""
    for attempt in range(attempts):
        r = subprocess.run(base + ["--format", "{{.Digest}}", "docker://" + ref], capture_output=True, text=True, timeout=180)
        digest = r.stdout.strip()
        if r.returncode != 0 and "media type" in (r.stderr or ""):
            raw = subprocess.run(base + ["--raw", "docker://" + ref], capture_output=True, timeout=180)
            if raw.returncode == 0 and raw.stdout.strip().startswith(b"{"):
                return "sha256:" + hashlib.sha256(raw.stdout).hexdigest(), ""
        if r.returncode == 0 and digest.startswith("sha256:"):
            return digest, ""
        error = (r.stderr or r.stdout)[-400:]
        if "manifest unknown" in error or "not found" in error:
            return None, error
        time.sleep(5 * (attempt + 1))
    return None, error


def config_names(ref: str) -> dict[str, Any]:
    auth = config().get("registry_auth_file")
    r = subprocess.run(["skopeo", "inspect", "--config"] + (["--authfile", auth] if auth else []) + ["docker://" + ref],
                       capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise MirrorError("cannot read the copy's configuration: " + (r.stderr or r.stdout)[-300:])
    cfg = (json.loads(r.stdout).get("config") or {})
    return {"env_names": sorted(e.split("=", 1)[0] for e in cfg.get("Env") or []), "cmd": cfg.get("Cmd"), "entrypoint": cfg.get("Entrypoint"),
            "workdir": cfg.get("WorkingDir"), "user": cfg.get("User")}


class _MirrorSession:
    """A CCE session of the source image with no container environment, recorded in the batch's
    session ledger (so `paperpipe.cce.reap` stops it if this process dies)."""

    def __init__(self, image: str):
        self.image = image
        self.sid = None
        self.pod = None
        self.ledger = ROOT / "resources" / "cce-ledger" / f"mirror-{_key(image)}-{int(time.time())}.json"

    def __enter__(self):
        from paperpipe.cce import CCEUnknown, _environment
        self.env, _ = _environment()
        save(self.ledger, {"state": "creating", "purpose": "mirror", "image": self.image, "at": time.time()})
        try:
            res = self.env.create_image_session(image_path=self.image, cpu_cores=2, memory=4, session_timeout=180, timeout=900)
        except Exception as error:  # noqa: BLE001 - the request may have reached the server
            save(self.ledger, {"state": "create_unknown", "purpose": "mirror", "image": self.image, "error": str(error)[-500:], "at": time.time()})
            raise CCEUnknown(f"mirror session create outcome unknown: {str(error)[-300:]}") from error
        self.sid = res["session_id"]
        save(self.ledger, {"state": "active", "session_id": self.sid, "purpose": "mirror", "image": self.image, "pid": os.getpid(),
                           "host": socket.gethostname(), "at": time.time()})
        m = re.search(r"/pods/(pod-[a-z0-9-]+)", res.get("pod_view_url") or "")
        if not m:
            raise MirrorError("the session receipt names no pod")
        self.pod = m.group(1)
        return self

    def __exit__(self, *exc):
        if self.sid:
            try:
                self.env.session_stop(self.sid)
                save(self.ledger, {"state": "stopped", "session_id": self.sid, "purpose": "mirror", "at": time.time()})
            except Exception as error:  # noqa: BLE001
                save(self.ledger, {"state": "stop_unknown", "session_id": self.sid, "purpose": "mirror", "error": str(error)[-300:], "at": time.time()})


def _publish(image: str, repo: str, tag: str, state_path, state: dict[str, Any]) -> None:
    import httpx
    service = _infra()["snapshot_service"].rstrip("/")
    with _MirrorSession(image) as ms:
        payload = {"pod_name": ms.pod, "image_repo": repo, "image_tag": tag}
        state.update(request=payload, submitted_at=time.time(), receipt=None, phase=None)
        save(state_path, state)
        with httpx.Client(trust_env=False, timeout=90) as c:
            r = c.post(service + "/snapshot", json=payload)
            r.raise_for_status()
            receipt = r.json()
            state["receipt"] = receipt
            save(state_path, state)
            if receipt.get("pod_name") != ms.pod:
                raise MirrorError("snapshot receipt names another pod")
            url = urljoin(service, receipt["links"]["status"])
            if urlparse(url).netloc != urlparse(service).netloc:
                raise MirrorError("snapshot status URL on another host")
            deadline = time.monotonic() + 7200
            while time.monotonic() < deadline:
                try:
                    s = c.get(url)
                except (httpx.TransportError, httpx.TimeoutException):
                    time.sleep(5)
                    continue
                if s.status_code in (408, 429, 500, 502, 503, 504):
                    time.sleep(5)
                    continue
                s.raise_for_status()
                phase = (s.json().get("status") or {}).get("phase")
                if phase != state.get("phase"):
                    state["phase"] = phase
                    save(state_path, state)
                if phase == "AgentCompleted":
                    return
                if phase == "AgentFailed":
                    raise MirrorError("snapshot failed (explicit terminal receipt)")
                time.sleep(5)
    raise MirrorError("snapshot publication timed out")


def mirror(image: str) -> dict[str, Any]:
    """{"ref", "digest", "pinned", "mirrored_from", "method", ...} of the CCR2 copy of `image`."""
    key = _key(image)
    folder = ROOT / "resources" / "mirrors"
    folder.mkdir(parents=True, exist_ok=True)
    state_path = folder / f"{key}.json"
    repo = config().get("mirror_repository") or DEFAULT_REPOSITORY
    tag = _tag(image)
    ref = f"{PUBLIC_HOST}/{repo}:{tag}"
    with open(folder / f"{key}.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = read(state_path, {}) if state_path.exists() else {}
        if state.get("result"):
            return state["result"]
        state.update(image=image, repo=repo, tag=tag, ref=ref)
        digest, _ = skopeo_digest(ref, attempts=1) if state.get("submitted_at") else (None, "")
        if digest is None:
            # Not published yet (or an earlier submission's outcome is unknown and nothing arrived): publish.
            state["attempts"] = state.get("attempts", 0) + 1
            if state["attempts"] > 3:
                raise MirrorError("three snapshot attempts gave no copy")
            _publish(image, repo, tag, state_path, state)
            digest, error = skopeo_digest(ref)
            if digest is None:
                raise MirrorError("the published copy cannot be read: " + error)
        names = config_names(f"{ref}")
        bad = [n for n in names["env_names"] if SENSITIVE.search(n) and n.upper() not in HARMLESS]
        state["copy_config"] = names
        if bad:
            save(state_path, state)
            raise MirrorError("the copy's configuration holds credential-like variables: " + ", ".join(bad))
        result = {"ref": ref, "digest": digest, "pinned": f"{PUBLIC_HOST}/{repo}@{digest}", "mirrored_from": image, "method": "rle-snapshot",
                  "env_names": names["env_names"], "at": time.time()}
        state["result"] = result
        save(state_path, state)
        return result


if __name__ == "__main__":
    import sys
    print(json.dumps(mirror(sys.argv[1]), ensure_ascii=False))
