"""Task base images: the DeepSWE image of a target, referenced on the registry's public endpoint and
pinned by digest (`skopeo inspect` with the batch's registry credential file; the credential is
only passed by path and never printed). CCE sessions pull the same repository on the VPC endpoint."""
from __future__ import annotations

import json
import subprocess
import threading
import time

from .common import ROOT, config, read, save

_LOCK = threading.Lock()


def pub_ref(image: str) -> str:
    return image.replace("-vpc.", "-pub.", 1)


def _registry_http_digest(ref: str) -> str | None:
    """Fast OCI/Docker v2 HTTP manifest digest lookup via paperpipe.prebuilt_delivery.Registry."""
    try:
        from paperpipe.prebuilt_delivery import HOST, Registry
        host, _, rest = ref.partition("/")
        if host != HOST:
            return None
        if "@" in rest:
            repo, version = rest.split("@", 1)
            if ":" in repo.rsplit("/", 1)[-1]:
                repo = repo.rsplit(":", 1)[0]
        else:
            repo, version = rest.rsplit(":", 1)
        reg = Registry(repo, push=False)
        _, dig = reg.get_manifest(version)
        return dig if dig and dig.startswith("sha256:") else None
    except Exception:  # noqa: BLE001 - fall back to skopeo inspect
        return None


def pinned(image: str) -> dict[str, str]:
    """{"ref": public tag reference, "digest": sha256:..., "pinned": ref@digest} (cached). An image on a
    registry the batch cannot read is first copied into the batch's CCR2 repository (mtnative.mirror);
    the result then also names "mirrored_from"."""
    path = ROOT / "resources" / "digests.json"
    with _LOCK:
        cache = read(path, {}) if path.exists() else {}
    if image in cache:
        return cache[image]
    from .mirror import mirror, owned
    if not owned(image):
        value = mirror(image)
        with _LOCK:
            cache = read(path, {}) if path.exists() else {}
            cache[image] = value
            save(path, cache)
        return value
    ref = pub_ref(image)
    fast = _registry_http_digest(ref)
    if fast:
        value = {"ref": ref, "digest": fast, "pinned": f"{ref}@{fast}", "at": time.time()}
        with _LOCK:
            cache = read(path, {}) if path.exists() else {}
            cache[image] = value
            save(path, cache)
        return value
    auth = config().get("registry_auth_file")
    base = ["skopeo", "inspect"] + (["--authfile", auth] if auth else [])
    error = ""
    for attempt in range(4):
        r = subprocess.run(base + ["--format", "{{.Digest}}", "docker://" + ref], capture_output=True, text=True, timeout=180)
        digest = r.stdout.strip()
        if r.returncode != 0 and "media type" in (r.stderr or ""):
            # A manifest skopeo cannot interpret (Docker v2s2 listing OCI layer types): its digest is the
            # sha256 of the manifest bytes the registry serves, which `--raw` returns unchanged.
            raw = subprocess.run(base + ["--raw", "docker://" + ref], capture_output=True, timeout=180)
            if raw.returncode == 0 and raw.stdout.strip().startswith(b"{"):
                import hashlib
                digest = "sha256:" + hashlib.sha256(raw.stdout).hexdigest()
                r = raw
        if r.returncode == 0 and digest.startswith("sha256:"):
            value = {"ref": ref, "digest": digest, "pinned": f"{ref}@{digest}", "at": time.time()}
            with _LOCK:
                cache = read(path, {}) if path.exists() else {}
                cache[image] = value
                save(path, cache)
            return value
        error = (r.stderr or r.stdout)[-400:]
        time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"cannot resolve the digest of {ref}: {error}")


if __name__ == "__main__":
    import sys
    print(json.dumps(pinned(sys.argv[1])))
