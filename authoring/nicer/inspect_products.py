"""Inspect archived NICER headers and actual orbit coverage without changing inputs."""

import argparse
import hashlib
import json
from pathlib import Path

from astropy.io import fits
import numpy as np

KEYS = ("OBS_ID", "OBJECT", "TIMESYS", "TIMEREF", "CLOCKAPP", "TIMEZERO",
        "MJDREFI", "MJDREFF", "TSTART", "TSTOP", "DATE-OBS", "DATE-END")


def inspect(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    with fits.open(path, memmap=False, lazy_load_hdus=True) as hdus:
        table = hdus["EVENTS"] if "EVENTS" in hdus else hdus["ORBIT"]
        result = {"file": path.name, "sha256": digest.hexdigest(), "kind": table.name,
                  "header": {key: table.header[key] for key in KEYS if key in table.header},
                  "rows": table.header["NAXIS2"]}
        identity = {hdu.name: str(hdu.header["OBS_ID"]).strip()
                    for hdu in hdus if "OBS_ID" in hdu.header}
        result["obsid_by_extension"] = identity
        identities = set(identity.values())
        result["resolved_obsid"] = next(iter(identities)) if len(identities) == 1 else None
        result["obsid_conflict"] = len(identities) > 1
        if table.name == "EVENTS":
            intervals = hdus["GTI"]
            starts = np.asarray(intervals.data["START"], dtype=float) + intervals.header.get("TIMEZERO", 0)
            stops = np.asarray(intervals.data["STOP"], dtype=float) + intervals.header.get("TIMEZERO", 0)
            result["gtis"] = len(starts)
            result["gti_extent_met"] = [float(starts.min()), float(stops.max())]
            result["native_exposure_s"] = float(np.sum(stops - starts))
            result["gti_headers"] = {key: intervals.header[key] for key in KEYS if key in intervals.header}
        else:
            times = np.asarray(table.data["TIME"], dtype=float) + table.header.get("TIMEZERO", 0)
            result["sample_extent_met"] = [float(times.min()), float(times.max())]
            result["largest_sample_gap_s"] = float(np.diff(times).max())
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", action="append", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    records = [inspect(path) for path in args.input]
    overlap = []
    for event in (r for r in records if r["kind"] == "EVENTS"):
        start, stop = event["gti_extent_met"]
        for orbit in (r for r in records if r["kind"] == "ORBIT"):
            left, right = orbit["sample_extent_met"]
            overlap.append({"events": event["file"], "orbit": orbit["file"],
                            "same_obsid": (event["resolved_obsid"] == orbit["resolved_obsid"]
                                           if event["resolved_obsid"] and orbit["resolved_obsid"] else None),
                            "covers_event_extent": left <= start and stop <= right})
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"files": records, "pairing_checks": overlap}, indent=2) + "\n")
    print(f"Inspected {len(records)} real products and {len(overlap)} event/orbit pairs")


if __name__ == "__main__":
    main()
