"""Prepare a minimal read-only root for our namespace backend (Linux amd64).
Only the four verified Python image layers below are supported. No general OCI parsing.
"""

import argparse
import hashlib
import json
import os
import platform
import tarfile
import tempfile
from pathlib import Path
from urllib.request import Request, urlopen

LAYERS = (
    "84a2afebaf4de2e8eb885634a69abd0087b79c947c53fa4f0481235d6dfadc6c",
    "2e8ff2a71e9573673dd17ca594722bd27eed7eb917debc0fb74ff9eb5d522ad1",
    "f9f25941dc135427be9d16894ce71a921adff16e2d43060139ed05c33fcd668e",
    "dbeb2af0e7bd53c2dff6896f9bde583874dc48fbb85d8cda0e9040dec5424ca8",
)


def download(digest, target):
    uri = "https://auth.docker.io/token?service=registry.docker.io&scope=repository:library/python:pull"
    with urlopen(uri, timeout=60) as auth:
        ticket = json.load(auth)["token"]
    request = Request(
        "https://registry-1.docker.io/v2/library/python/blobs/sha256:" + digest,
        headers={"Authorization": "Bearer " + ticket},
    )
    import requests

    # requests strips Authorization on cross-host blob redirects.
    with requests.get(
        request.full_url, headers=dict(request.header_items()), stream=True, timeout=90
    ) as r:
        if not r.ok:
            raise RuntimeError("public image retrieval failed (HTTP %d)" % r.status_code)
        with target.open("wb") as fp:
            for chunk in r.iter_content(1024 * 1024):
                fp.write(chunk)


def extract(member, where):
    if member.name.split("/")[0] not in ("usr", "etc"):
        return None
    if member.issym() and member.linkname.startswith("/"):
        member = member.replace(
            linkname=os.path.relpath(member.linkname, "/" + os.path.dirname(member.name))
        )
    if member.name.rsplit("/", 1)[-1].startswith(".wh."):
        raise ValueError("unexpected image whiteout")
    return tarfile.data_filter(member, where)


def prepare(cache, online):
    if platform.machine() != "x86_64":
        raise SystemExit("managed image is amd64 only, use Docker for arm64")
    cache.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        stage = Path(tmp)
        img = stage / "root"
        img.mkdir()
        for i, digest in enumerate(LAYERS):
            path = cache / f"{i}.tar.gz"
            if not path.exists() and online:
                download(digest, stage / "layer")
                if hashlib.sha256((stage / "layer").read_bytes()).hexdigest() != digest:
                    raise RuntimeError("unexpected layer")
                (stage / "layer").rename(path)
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise SystemExit("missing or invalid local image layer " + str(i))
            with tarfile.open(path) as archive:
                archive.extractall(img, filter=extract)
        if not (img / "usr/local/bin/python3.12").is_file():
            raise RuntimeError("unexpected interpreter layout")
        for name in ("bin", "sbin", "lib", "lib64"):
            (img / name).symlink_to("usr/" + name)
        dest = cache / "root"
        if dest.exists():
            if not (dest / ".inkbook-image").is_file():
                raise RuntimeError("refusing to replace unrelated root")
            dest.rename(stage / "previous")
        (img / ".inkbook-image").write_text("\n".join(LAYERS))
        img.rename(dest)
    print("Verified and prepared four Python image layers")


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("cache", type=Path)
    cli.add_argument("--download", action="store_true", help="one-time online staging")
    args = cli.parse_args()
    prepare(args.cache.resolve(), args.download)
