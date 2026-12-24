"""Official base images, mirrored from docker.io into CCR (CCE only accepts CCR image paths).

The generated Dockerfiles keep the docker.io reference pinned by digest (linux/amd64 manifest);
CCE sessions use the CCR copy of the same manifest. Mirroring copies registry to registry with
skopeo, so nothing lands in the local podman storage.
"""
from __future__ import annotations

import json
import os
import subprocess
import time

from .common import ROOT, config, read, save

MENU = [
    # Python (Debian-based images ship git, curl and build tools)
    "python:3.6-stretch", "python:3.7-bullseye", "python:3.8-bookworm", "python:3.9-bookworm", "python:3.10-bookworm",
    "python:3.11-bookworm", "python:3.12-bookworm", "python:3.13-bookworm",
    # Go
    "golang:1.16-bullseye", "golang:1.18-bullseye", "golang:1.19-bullseye", "golang:1.20-bookworm", "golang:1.21-bookworm",
    "golang:1.22-bookworm", "golang:1.23-bookworm", "golang:1.24-bookworm",
    # Node
    "node:12-bullseye", "node:14-bullseye", "node:16-bullseye", "node:18-bookworm", "node:20-bookworm", "node:22-bookworm",
    # Rust
    "rust:1.60-bullseye", "rust:1.65-bullseye", "rust:1.70-bookworm", "rust:1.75-bookworm", "rust:1.80-bookworm", "rust:1.85-bookworm",
    # Java
    "maven:3.8-openjdk-8", "maven:3.9-eclipse-temurin-11", "maven:3.9-eclipse-temurin-17", "maven:3.9-eclipse-temurin-21",
    "gradle:7.6-jdk11", "gradle:7.6-jdk17", "gradle:8.10-jdk17", "gradle:8.10-jdk21",
    # PHP
    "php:7.4-cli-bullseye", "php:8.0-cli-bullseye", "php:8.1-cli-bookworm", "php:8.2-cli-bookworm", "php:8.3-cli-bookworm",
    # Ruby
    "ruby:2.7-bullseye", "ruby:3.0-bullseye", "ruby:3.1-bookworm", "ruby:3.2-bookworm", "ruby:3.3-bookworm",
    # C / C++
    "gcc:9", "gcc:11", "gcc:12", "gcc:13", "gcc:14",
    # Generic
    "debian:bullseye", "debian:bookworm", "ubuntu:20.04", "ubuntu:22.04", "ubuntu:24.04",
]


def ccr_tag(name: str) -> str:
    return name.replace(":", "-").replace("/", "-")


def mirror(names: list[str] | None = None, workers: int = 4) -> dict:
    """Copy docker.io/library/<name> straight into CCR with skopeo (registry to registry).

    Nothing is written to the local podman storage. Resumable: names that already have a CCR
    reference are skipped. Results are saved as each copy finishes.
    """
    import concurrent.futures
    import threading

    cfg = config()
    path = ROOT / "resources" / "images.json"
    images = read(path, {})
    auth = cfg["registry_auth_file"]
    lock = threading.Lock()

    def one(name: str):
        if name in images and images[name].get("ccr_ref"):
            return name, images[name]
        src = f"docker://docker.io/library/{name}"
        dst = f"{cfg['images']['mirror_prefix']}:{ccr_tag(name)}"
        started = time.time()
        digest = subprocess.run(["skopeo", "inspect", "--override-os", "linux", "--override-arch", "amd64", "--format", "{{.Digest}}", src],
                                capture_output=True, text=True, timeout=600)
        if digest.returncode:
            return name, {"error": f"inspect failed: {digest.stderr[-400:]}"}
        docker_digest = digest.stdout.strip()
        copy = subprocess.run(["skopeo", "copy", "--retry-times", "3", "--override-os", "linux", "--override-arch", "amd64", "--dest-authfile", auth,
                               f"docker://docker.io/library/{name.split(':')[0]}@{docker_digest}", f"docker://{dst}"],
                              capture_output=True, text=True, timeout=3600)
        if copy.returncode:
            return name, {"error": f"copy failed: {copy.stderr[-400:]}"}
        pushed = subprocess.run(["skopeo", "inspect", "--authfile", auth, "--format", "{{.Digest}}", f"docker://{dst}"], capture_output=True, text=True, timeout=600)
        ccr_digest = pushed.stdout.strip() if pushed.returncode == 0 else None
        return name, {"docker_ref": f"docker.io/library/{name}", "docker_digest": docker_digest, "ccr_ref": f"{dst}@{ccr_digest}" if ccr_digest else dst,
                      "seconds": round(time.time() - started, 1), "method": "skopeo-copy"}

    todo = [n for n in (names or MENU) if not (images.get(n) or {}).get("ccr_ref")]
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for future in concurrent.futures.as_completed([pool.submit(one, n) for n in todo]):
            name, value = future.result()
            with lock:
                images[name] = value
                save(path, images)
            print(json.dumps({name: value}), flush=True)
    return images


CRANE = ROOT / "resources" / "tools" / "crane"


def mirror_cce(names: list[str] | None = None, workers: int = 4) -> dict:
    """Copy docker.io/library/<name> into CCR from inside a CCE session (registry to registry).

    D1's uplink to the CCR public endpoint can be saturated by other jobs; CCE sessions sit next
    to CCR. `crane` (verified binary under resources/tools) copies the linux/amd64 manifest
    unchanged, so the CCR digest equals the docker.io digest pinned in the Dockerfiles. The push
    credential is copied to /dev/shm in the session for the copy only and removed afterwards; it is
    never printed. Resumable: names with a CCR reference are skipped.
    """
    import concurrent.futures
    import shlex
    import threading

    from .cce import Session

    cfg = config()
    path = ROOT / "resources" / "images.json"
    images = read(path, {})
    todo = [n for n in (names or MENU) if not (images.get(n) or {}).get("ccr_ref")]
    if not todo:
        return images
    lock = threading.Lock()
    with Session("mirror", cfg["images"]["bootstrap"], 4, 16, minutes=480, slot_pool="web") as s:
        s.put(CRANE, "/usr/local/bin/crane")
        s.check("chmod 0755 /usr/local/bin/crane && crane version && mkdir -p /dev/shm/dc && chmod 700 /dev/shm/dc", 120)
        s.put(cfg["registry_auth_file"], "/dev/shm/dc/config.json")
        # Pushes go to the registry's VPC endpoint (the public one stalls for uploads); the same
        # credential is registered for it in the session-local copy.
        s.check("python3 -c 'import json; p=\"/dev/shm/dc/config.json\"; c=json.load(open(p)); a=c[\"auths\"]; "
                "[a.setdefault(k.replace(\"-pub.\", \"-vpc.\"), a[k]) for k in list(a) if \"-pub.\" in k]; json.dump(c, open(p, \"w\"))'", 120)
        try:
            def one(name: str):
                repo = name.split(":")[0]
                dst = f"{cfg['images']['mirror_prefix']}:{ccr_tag(name)}"
                push = dst.replace("-pub.", "-vpc.")
                started = time.time()
                err = f"/tmp/copy-{ccr_tag(name)}.err"
                cmd = (f"export DOCKER_CONFIG=/dev/shm/dc; d=$(crane digest --platform linux/amd64 {shlex.quote('docker.io/library/' + name)}) && "
                       f"timeout 3000 crane copy --platform linux/amd64 {shlex.quote('docker.io/library/' + repo)}@$d {shlex.quote(push)} >/dev/null 2>{err}; rc=$?; "
                       f"[ $rc -eq 0 ] || {{ tail -c 400 {err}; exit $rc; }}; echo $d; crane digest {shlex.quote(push)}")
                r = s.run(cmd, timeout=3600)
                lines = r["stdout"].split()
                if r["rc"] != 0 or len(lines) < 2:
                    return name, {"error": f"crane copy failed rc={r['rc']}: {(r['stdout'] + r['stderr'])[-300:]}", "method": "crane-in-cce"}
                docker_digest, ccr_digest = lines[-2], lines[-1]
                return name, {"docker_ref": f"docker.io/library/{name}", "docker_digest": docker_digest, "ccr_ref": f"{dst}@{ccr_digest}",
                              "digest_identical": docker_digest == ccr_digest, "seconds": round(time.time() - started, 1), "method": "crane-in-cce"}

            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                for future in concurrent.futures.as_completed([pool.submit(one, n) for n in todo]):
                    name, value = future.result()
                    with lock:
                        images = read(path, {})
                        images[name] = value
                        save(path, images)
                    print(json.dumps({name: value}), flush=True)
        finally:
            s.run("rm -rf /dev/shm/dc", 120)
    return images


def available() -> dict:
    return {k: v for k, v in read(ROOT / "resources" / "images.json", {}).items() if v.get("ccr_ref") and v.get("docker_digest")}
