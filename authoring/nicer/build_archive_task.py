"""Build an isolated Harbor candidate from hash-checked real NICER inputs."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import tarfile

ROOT = Path(__file__).resolve().parents[2]
TRAIN = ("1013010101", "1013010102", "1013010105", "1013010107")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--inputs", required=True, type=Path, help="Existing nicer-joint authoring input directory")
    p.add_argument("--out", required=True, type=Path)
    args = p.parse_args()
    if args.out.exists():
        raise ValueError("Refusing to overwrite candidate workspace")
    shutil.copytree(ROOT/"authoring/nicer/archive_task",args.out,ignore=shutil.ignore_patterns("__pycache__"))
    env = args.out/"environment"
    inventory = {x["file"]:x["sha256"] for x in json.loads((ROOT/"research/nicer-joint/product-inventory.json").read_text())["files"]}
    inventory["1013010105.events.fits.gz"] = json.loads((ROOT/"research/nicer-joint/0105-source.json").read_text())["derived_sha256"]
    rows = []
    sources = []
    for obs in TRAIN:
        sources += [args.inputs/"data-five-visits"/(obs+".events.fits.gz")]
        sources += [args.inputs/"data-five-visits"/(obs+".orb.gz")]
    sources += [args.inputs/"public-sources"/(obs+".orb.gz") for obs in ("1013010104","1013010106")]
    with tarfile.open(env/"products.tar","w",dereference=True) as archive:
        for source in sources:
            actual = digest(source)
            if actual != inventory[source.name]:
                raise ValueError("Input checksum mismatch: "+source.name)
            archive.add(source,arcname=source.name,recursive=False)
            obs = source.name.split(".")[0]
            suffix = f"auxil/ni{obs}.orb.gz" if source.name.endswith("orb.gz") else f"xti/event_cl/ni{obs}_0mpu7_cl.evt.gz"
            rows.append({"file":source.name,"sha256":actual,"archive_url":f"https://nasa-heasarc.s3.amazonaws.com/nicer/data/obs/2017_08/{obs}/{suffix}",
                         "subset":"EVENTS retains original TIME, PI, DET_ID and native GTI; DET_ID=0 except 1013010107 retains the supplied full-array 20s interval"})
        duplicate = sources[2]
        archive.add(duplicate,arcname="repeat-download.events.fits.gz",recursive=False)
        rows.append({**rows[2],"file":"repeat-download.events.fits.gz","duplicate_of":duplicate.name})
    (env/"products.json").write_text(json.dumps(rows,indent=2)+"\n")
    config = {"visits":list(TRAIN),"pi_range":[100,650],"detector_ids":None,
              "tt_windows":{obs:None for obs in TRAIN},"epoch_tdb_mjd":57971.5,
              "frequency_range_hz":[29.639656,29.639704],"derivative_range_hz_per_s":[-4.25e-10,-3.15e-10],"phase_bins":32}
    (env/"fit.json").write_text(json.dumps(config,indent=2)+"\n")
    shutil.copyfile(ROOT/"tasks/nicer-archive-timing/environment/de421.bsp",env/"de421.bsp")
    held = args.out/"tests/holdout"
    held.mkdir()
    calibrated=ROOT/"authoring/nicer/archive_task/tests/cases.calibrated.json"
    if calibrated.exists():
        shutil.copyfile(calibrated,held/'cases.json')
    for suffix in ("events.fits.gz","orb.gz"):
        source = args.inputs/"data"/("1013010103."+suffix)
        if digest(source) != inventory[source.name]:
            raise ValueError("Held-out input checksum mismatch")
        shutil.copyfile(source,held/source.name)
    (args.out/"input-fingerprint.json").write_text(json.dumps({str(x.relative_to(args.out)):digest(x) for x in args.out.rglob("*") if x.is_file()},indent=2)+"\n")
    print(args.out)


if __name__ == "__main__":
    main()
