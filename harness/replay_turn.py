"""Replay observed V2 source package changes. Candidate code never runs on the host."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile

ROOT=Path(__file__).resolve().parent.parent


def snapshots(trial):
    task=trial.name.split("__")[0]
    folder={"notebook-rebase":"inkbook","settlement-desk":"desk"}[task]
    prefix="/app/"+folder+"/"
    files={}
    turn=0
    previous=None
    for line in (trial/"agent/observable.jsonl").read_text().splitlines():
        event=json.loads(line)
        if event["event"]=="assistant":
            turn=event["turn"]
        if event["event"]!="files":
            continue
        for path,value in event["changes"].items():
            if not path.startswith(prefix):
                continue
            name=path[len(prefix):]
            if "/" in name or not name.endswith(".py"):
                continue
            if value is None:
                files.pop(name,None)
            elif type(value) is str:
                files[name]=value.encode()
            else:
                files[name]=base64.b64decode(value["base64"],validate=True)
        digest=hashlib.sha256()
        for name,raw in sorted(files.items()):
            digest.update(name.encode()+b"\0"+raw+b"\0")
        key=digest.hexdigest()
        if turn and previous!=key:
            yield dict(turn=turn, seconds=event["seconds"],sha256=key),task,folder,files.copy()
        previous=key


def run_snapshot(entry):
    meta,task,folder,files=entry
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp)/folder
        base.mkdir()
        for name,raw in files.items():
            (base/name).write_bytes(raw)
        raw=subprocess.check_output(["bash","harness/recheck.sh",task,tmp],cwd=ROOT,text=True)
        return {**meta,**json.loads(raw)}


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("trial",type=Path)
    cli.add_argument("--turn",type=int)
    args=cli.parse_args()
    for entry in snapshots(args.trial):
        if args.turn is None or entry[0]["turn"]==args.turn:
            print(json.dumps(run_snapshot(entry),sort_keys=True),flush=True)


if __name__=="__main__":
    main()
