"""Derive small, lossless detector subsets from authenticated HEASARC downloads."""

import argparse
import gzip
import hashlib
import json
from pathlib import Path
import shutil
import tempfile

from astropy.io import fits
import numpy as np


TRAIN = ("1013010101", "1013010102", "1013010103")
HOLDOUT = "1013010107"
BLOCK = 262144
REQUIRED_TIME_KEYS = ("MJDREFI", "MJDREFF", "TIMESYS", "TIMEZERO")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def subset(source, target, detector):
    with tempfile.TemporaryDirectory() as scratch:
        expanded = Path(scratch) / "events.fits"
        with gzip.open(source, "rb") as incoming, expanded.open("wb") as output:
            shutil.copyfileobj(incoming, output, length=4 * 1024**2)
        with fits.open(expanded, memmap=True) as raw:
            events, intervals = raw["EVENTS"], raw["GTI"]
            for frame in (events, intervals):
                if any(key not in frame.header for key in REQUIRED_TIME_KEYS):
                    raise ValueError("Missing timestamp metadata")
                if frame.header["TIMESYS"].strip() != "TT":
                    raise ValueError("Expected uncorrected NICER TT timestamps")
            parts = []
            for offset in range(0, len(events.data), BLOCK):
                chunk = events.data[offset:offset + BLOCK]
                keep = slice(None) if detector is None else chunk["DET_ID"] == detector
                parts.append((chunk["TIME"][keep].copy(), chunk["PI"][keep].copy(),
                              chunk["DET_ID"][keep].copy()))
            times, pi, ids = (np.concatenate(column) for column in zip(*parts))
            if not len(times) or np.any(np.diff(times) < 0):
                raise ValueError("Expected a nonempty ordered event stream")
            header = events.header.copy()
            for key in ("CHECKSUM", "DATASUM"):
                if key in header:
                    del header[key]
            compact = fits.BinTableHDU.from_columns([
                fits.Column(name="TIME", format="D", unit="s", array=times),
                fits.Column(name="PI", format="J", array=pi),
                fits.Column(name="DET_ID", format="I", array=ids),
            ], header=header, name="EVENTS")
            with target.open("xb") as output, gzip.GzipFile(filename="", fileobj=output, mode="wb", mtime=0) as gz:
                fits.HDUList([raw[0].copy(), compact, intervals.copy()]).writeto(gz)
            return {"source_rows": len(events.data), "rows": len(times), "gtis": len(intervals.data),
                    "detector": detector, "date_obs": events.header["DATE-OBS"],
                    "date_end": events.header["DATE-END"], "obsid": events.header["OBS_ID"],
                    "first_tt_met": float(times[0] + events.header["TIMEZERO"]),
                    "last_tt_met": float(times[-1] + events.header["TIMEZERO"])}


def inspect_derived(path, orbit):
    with fits.open(path, memmap=False) as hdus, fits.open(orbit, memmap=False) as orbit_hdus:
        table = hdus["EVENTS"]
        header = orbit_hdus["ORBIT"].header
        return {"rows": len(table.data), "gtis": len(hdus["GTI"].data),
                "date_obs": header["DATE-OBS"], "date_end": header["DATE-END"],
                "obsid": header["OBS_ID"], "detector": 0,
                "first_tt_met": float(table.data["TIME"][0] + table.header["TIMEZERO"]),
                "last_tt_met": float(table.data["TIME"][-1] + table.header["TIMEZERO"])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True, help="Old NICER task environment")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    index = {row["obsid"]: row for row in json.loads((args.raw / "events-receipt.json").read_text())}
    args.out.mkdir(parents=True, exist_ok=False)
    records = []
    for obsid in (*TRAIN, HOLDOUT):
        target = args.out / f"{obsid}.events.fits.gz"
        orbit = args.out / f"{obsid}.orb.gz"
        if obsid == TRAIN[0]:
            shutil.copyfile(args.baseline / "crab.detector00.fits.gz", target)
            shutil.copyfile(args.baseline / "crab.orbit.fits.gz", orbit)
            metadata = inspect_derived(target, orbit)
            metadata["existing_source_manifest"] = "tasks/nicer-archive-timing/environment/products.json"
        else:
            row = index[obsid]
            source = args.raw / f"{obsid}.evt.gz"
            origin_orbit = args.raw / f"{obsid}.orb.gz"
            if digest(source) != row["event_sha256"] or digest(origin_orbit) != row["orbit_sha256"]:
                raise ValueError(f"Archive checksum mismatch for {obsid}")
            metadata = row | subset(source, target, None if obsid == HOLDOUT else 0)
            shutil.copyfile(origin_orbit, orbit)
        metadata.update(derived_sha256=digest(target), derived_bytes=target.stat().st_size,
                        role="withheld" if obsid == HOLDOUT else "training")
        records.append(metadata)
        print(obsid, metadata["rows"], metadata["gtis"], metadata["role"], flush=True)
    shutil.copyfile(args.baseline / "de421.bsp", args.out / "de421.bsp")
    (args.out / "provenance.json").write_text(json.dumps(records, indent=2) + "\n")


if __name__ == "__main__":
    main()
