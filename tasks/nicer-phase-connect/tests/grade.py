"""Grade phase connection with independent PINT times and held-out event lists."""

import json
import math
import os
from pathlib import Path
import tempfile

from astropy.io import fits
import numpy as np

from clock import reference_clock
from common import child, result, submission

DATA = Path("/app/data")
PRIVATE = Path("/tests/holdout")


def met(table, key):
    return np.asarray(table.data[key], dtype=np.float64) + table.header["TIMEZERO"]


def read_visit(obsid, directory, epoch):
    with fits.open(directory / f"{obsid}.events.fits.gz", memmap=False) as hdus:
        events, gtis = hdus["EVENTS"], hdus["GTI"]
        starts, stops = met(gtis, "START"), met(gtis, "STOP")
        event = met(events, "TIME")
        pi = events.data["PI"].copy()
        intervals = np.searchsorted(starts, event, side="right") - 1
        good = (intervals >= 0) & (event < stops[intervals])
        evaluate = reference_clock(events.header, starts, stops, directory / f"{obsid}.orb.gz",
                                   (DATA / "de421.bsp").resolve(), "nicer-connected-" + obsid)
        return pi[good], evaluate(event[good], epoch), float((stops-starts).sum())


def number(x):
    # JSON integers can exceed the range of all floating-point measurements.
    try:
        return type(x) in (int, float) and math.isfinite(x)
    except OverflowError:
        return False


def vector(x, size):
    return isinstance(x, list) and len(x) == size and all(number(value) for value in x)


def unique(pairs):
    answer = dict(pairs)
    if len(answer) != len(pairs):
        raise ValueError("repeated JSON key")
    return answer


def parse(raw, visits):
    if raw is None:
        raise ValueError("missing output")
    data = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(data, dict) or set(data) != {"frequency_hz", "derivative_hz_per_s", "coherent_power", "visits"}:
        raise ValueError("unexpected top-level keys")
    if not all(number(data[k]) for k in ("frequency_hz", "derivative_hz_per_s", "coherent_power")):
        raise ValueError("non-finite model or score")
    if not isinstance(data["visits"], dict) or set(data["visits"]) != set(visits):
        raise ValueError("wrong training visits")
    for report in data["visits"].values():
        if not isinstance(report, dict) or set(report) != {"events", "tt_exposure_s", "tdb_probes_s", "mean_h1", "mean_h2"}:
            raise ValueError("unexpected visit report keys")
        if (type(report["events"]) is not int or not number(report["tt_exposure_s"])
                or not vector(report["tdb_probes_s"], 3) or not vector(report["mean_h1"], 2)
                or not vector(report["mean_h2"], 2)):
            raise ValueError("invalid visit quantities")
    return data


def phasors(times, f0, f1):
    # Arguments are centered barycentric seconds and stay well within double precision.
    alpha = 2 * np.pi * np.remainder((f0 + 0.5 * f1 * times) * times, 1.0)
    return np.array([complex(np.sum(np.cos(n*alpha)), np.sum(np.sin(n*alpha))) for n in (1, 2)])


def validate(data, training, holdout, expected_power, config, check):
    f0, f1 = data["frequency_hz"], data["derivative_hz_per_s"]
    allowed = (config["frequency_range_hz"][0] <= f0 <= config["frequency_range_hz"][1] and
               config["derivative_range_hz_per_s"][0] <= f1 <= config["derivative_range_hz_per_s"][1])
    check("parameters", allowed)
    if not allowed:
        return
    sums = np.zeros(2, dtype=complex)
    n = 0
    for key, (times, exposure) in training.items():
        t = data["visits"][key]
        ok = t["events"] == len(times) and abs(t["tt_exposure_s"] - exposure) <= 5e-6
        check("selection", ok, obsid=key)
        error = float(np.max(np.abs(times[[0,len(times)//2,-1]] - t["tdb_probes_s"])))
        check("clock", error <= 5e-6, obsid=key, max_abs_seconds=error)
        waves = phasors(times, f0, f1)
        given = np.array([complex(*t["mean_h1"]), complex(*t["mean_h2"])])
        check("diagnostics", bool(np.all(np.abs(waves / len(times) - given) <= 0.00012)), obsid=key)
        sums += waves
        n += len(times)
    power = float(2 * np.sum(abs(sums)**2) / n)
    check("coherence", power >= 0.99 * expected_power and abs(data["coherent_power"] - power) <= max(0.2, 0.001*power),
          observed_power=power, reference_power=expected_power)
    for key, times in holdout.items():
        check_wave = phasors(times, f0, f1)[0]
        offset = float(np.angle(check_wave * np.conjugate(sums[0])) / (2 * np.pi))
        check("holdout", abs(offset) <= 0.08, obsid=key, absolute_phase_cycles=abs(offset))


def grade():
    raw = submission("/app/analyze.py")
    if raw is None:
        return [{"name": "source artifact", "group": "submission", "passed": False}]
    cfg = json.loads((DATA / "fit.json").read_text())
    spec = json.loads((PRIVATE / "cases.json").read_text())
    visits = {obs: read_visit(obs, DATA, cfg["epoch_tdb_mjd"]) for obs in cfg["visits"]}
    withheld = {obs: read_visit(obs, PRIVATE, cfg["epoch_tdb_mjd"]) for obs in spec["independent_observations"]}
    checks = []
    with tempfile.TemporaryDirectory(prefix="nicer-phase-verifier-") as tmp:
        tmp = Path(tmp)
        tmp.chmod(0o755)
        program = tmp / "candidate.py"
        program.write_bytes(raw)
        program.chmod(0o444)
        for name, case in spec["configurations"].items():
            def check(group, passed, **extra):
                checks.append({"name": name + "-" + group, "group": group, "passed": bool(passed), **extra})

            current = {**cfg, "pi_range": case["pi_range"]}
            work = tmp / name
            work.mkdir()
            os.chown(work, 65534, 65534)
            (work / "config.json").write_text(json.dumps(current))
            out = work / "output.json"
            code, _, _ = child([str(program), "--data", str(DATA), "--config", str(work / "config.json"),
                                "--out", str(out)], cwd=work, scratch=work, timeout=240)
            try:
                if code:
                    raise ValueError("candidate exited with " + str(code))
                report = parse(submission(out), cfg["visits"])
            except (ValueError, OSError) as error:
                check("format", False, error=str(error)[:160])
                continue
            check("format", True)

            def energy(pi, times):
                low, high = current["pi_range"]
                return times[(pi >= low) & (pi < high)]

            train = {key: (energy(pi, times), exposure) for key, (pi, times, exposure) in visits.items()}
            held = {key: energy(pi, times) for key, (pi, times, _) in withheld.items()}
            validate(report, train, held, case["verified_reference_power"], current, check)
    return checks


if __name__ == "__main__":
    result(grade())
