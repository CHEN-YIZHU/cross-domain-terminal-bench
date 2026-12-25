"""Stage the exact evaluated Mini-SWE source without model or network calls."""
import argparse
import hashlib
import json
from pathlib import Path
import tarfile

ROOT=Path(__file__).resolve().parents[1]


def prepare(out=None):
    out=Path(out or ROOT/'vendor/mini-swe-runtime').resolve()
    archive=ROOT/'harness/agent-config/mini-swe-agent-runtime.tgz'
    expected=(ROOT/'harness/agent-config/mini-swe-agent-runtime.sha256').read_text().split()[0]
    if hashlib.sha256(archive.read_bytes()).hexdigest()!=expected:raise RuntimeError('Mini-SWE source archive mismatch')
    if not out.exists():
        out.mkdir(parents=True)
        with tarfile.open(archive) as stream:
            for m in stream.getmembers():
                if not (m.isfile() or m.isdir()) or not (out/m.name).resolve().is_relative_to(out):
                    raise RuntimeError('Unexpected runtime archive member')
            stream.extractall(out,filter='data')
    files=json.loads((out/'SOURCE-SHA256.json').read_text())
    for name,digest in files.items():
        if hashlib.sha256((out/name).read_bytes()).hexdigest()!=digest:raise RuntimeError('Mini-SWE source file mismatch: '+name)
    return out


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--out',type=Path);a=p.parse_args();print(prepare(a.out))


if __name__=='__main__':main()
