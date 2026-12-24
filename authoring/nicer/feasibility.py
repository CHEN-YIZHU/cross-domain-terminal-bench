"""Check phase-connection and forecast discrimination before freezing a task."""

import argparse
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import time

from astropy.io import fits
from astropy.utils import iers
import numpy as np
from scipy.optimize import minimize

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "tasks/nicer-crab-timing"
TRAIN = ("1013010101", "1013010102", "1013010103")
HOLDOUT = "1013010107"
EPOCH = 57971.5
F_REF = 29.63968
FDOT_REF = -3.7e-10
SCALES = np.array([1e-5, 1e-10])


def load_module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def archive_visit(data, obsid, pi_range, explicit, pindep=None):
    orbit = data / f"{obsid}.orb.gz"
    kernel = (data / "de421.bsp").resolve()
    with fits.open(data / f"{obsid}.events.fits.gz", memmap=False) as fits_file:
        events, gtis = fits_file["EVENTS"], fits_file["GTI"]
        event = explicit.met(events.data["TIME"], events.header)
        starts = explicit.met(gtis.data["START"], gtis.header)
        stops = explicit.met(gtis.data["STOP"], gtis.header)
        assert np.all(np.diff(starts) >= 0) and np.all(stops > starts)
        assert np.all(starts[1:] >= stops[:-1])
        pi = events.data["PI"]
        nearest = np.searchsorted(starts, event, side="right") - 1
        mask = (nearest >= 0) & (event < stops[nearest]) & (pi >= pi_range[0]) & (pi < pi_range[1])
        times = event[mask]
        values = np.concatenate((times, starts, stops))
        bary = explicit.coordinate_clock(values, events.header, orbit, kernel, EPOCH)
        crosscheck = None
        if pindep is not None:
            with tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                (work / "crab.orbit.fits.gz").symlink_to(orbit.resolve())
                (work / "de421.bsp").symlink_to(kernel)
                pindep.DATA = work
                mapping = pindep.reference_clock(events.header, starts, stops)
                sample = np.r_[np.linspace(0, len(times) - 1, 257, dtype=int),
                               np.arange(len(times), len(values))]
                crosscheck = float(np.max(np.abs(mapping(values[sample], EPOCH) - bary[sample])))
        return bary[:len(times)], {
            "obsid": obsid, "events": len(times), "gtis": len(starts),
            "gtis_native_seconds": float((stops-starts).sum()),
            "first_tdb_seconds": float(bary[0]), "last_tdb_seconds": float(bary[len(times)-1]),
            "pint_sample_max_seconds": crosscheck,
        }


def moments(times, width):
    labels, group = np.unique(np.floor(times / width).astype(np.int64), return_inverse=True)
    centers = (labels + 0.5) * width
    base = np.remainder(F_REF * times + 0.5 * FDOT_REF * times**2, 1)
    result = []
    for harmonic in (1, 2):
        z = np.exp(2j * np.pi * harmonic * base)
        result.append(np.bincount(group, weights=z.real, minlength=len(centers))
                      + 1j * np.bincount(group, weights=z.imag, minlength=len(centers)))
    return centers, result


def ranked_grid(times):
    centers, harmonics = moments(times, 16.0)
    x = np.arange(-120, 121) * 2e-7
    y = np.arange(-55, 56) * 1e-12
    grid = np.zeros((len(x), len(y)))
    for h, c in enumerate(harmonics, 1):
        a = np.exp(2j * np.pi * h * np.outer(x, centers)) * c
        b = np.exp(1j * np.pi * h * np.outer(centers**2, y))
        grid += abs(a @ b)**2
    maxima = []
    for rank in np.argsort(grid, axis=None)[::-1]:
        i, j = np.unravel_index(rank, grid.shape)
        if any(abs(i-imi) <= 6 and abs(j-imj) <= 6 for imi, imj in maxima):
            continue
        maxima.append((i, j))
        if len(maxima) == 12:
            break
    return [(x[i], y[j]) for i, j in maxima], {"size": list(grid.shape), "time_binning_s": 16.0}


def exact_statistics(times, frequency, derivative):
    phi = np.remainder(frequency * times + 0.5 * derivative * times**2, 1.0)
    wave = np.exp(2j * np.pi * phi)
    return float(2.0 / len(times) * (abs(wave.sum())**2 + abs((wave**2).sum())**2)), wave.mean()


def refine(times, df, dfdot):
    def objective(delta):
        f, d = np.array([F_REF, FDOT_REF]) + SCALES * delta
        return -exact_statistics(times, f, d)[0]

    center = np.array([df, dfdot]) / SCALES
    limits = np.array([3e-7, 2e-12]) / SCALES
    point = minimize(objective, center, method="Nelder-Mead",
                     bounds=np.column_stack([center-limits, center+limits]),
                     options={"xatol": 1e-7, "fatol": 1e-6, "maxiter": 120})
    f, d = np.array([F_REF, FDOT_REF]) + SCALES * point.x
    return float(-point.fun), float(f), float(d)


def evaluate(visits, train):
    fit = np.concatenate([visits[o] for o in train])
    alternatives, evidence = ranked_grid(fit)
    solutions = sorted((refine(fit, df, dfdot) for df, dfdot in alternatives), reverse=True)
    no_drift_axis = np.arange(-60, 61) * 8e-7
    no_drift = max((exact_statistics(fit, F_REF+x, 0.0)[0], F_REF+x, 0.0) for x in no_drift_axis)

    def evaluate_solution(solution):
        score, frequency, derivative = solution
        _, reference_phase = exact_statistics(fit, frequency, derivative)
        stats = {}
        for obs, times in visits.items():
            power, phase = exact_statistics(times, frequency, derivative)
            stats[obs] = {"power": power, "first_harmonic": float(abs(phase)),
                          "relative_phase_cycles": float(np.angle(phase * np.conjugate(reference_phase)) / (2*np.pi))}
        return {"fit_power": score, "frequency_hz": frequency, "derivative_hz_per_s": derivative,
                "observations": stats}

    return {"grid": evidence, "best": evaluate_solution(solutions[0]),
            "next_distinct_peak": evaluate_solution(solutions[1]),
            "radio_prior_only": evaluate_solution((exact_statistics(fit, F_REF, FDOT_REF)[0], F_REF, FDOT_REF)),
            "best_sampled_no_drift": evaluate_solution(no_drift)}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--pint", action="store_true", help="Compare sampled clocks against independent PINT")
    p.add_argument("--train", action="append", help="Training observation ID, repeat for at least three visits")
    p.add_argument("--holdout", default=HOLDOUT)
    args = p.parse_args()
    train = tuple(args.train or TRAIN)
    if len(set(train)) < 3 or len(set(train)) != len(train) or args.holdout in train:
        p.error("Choose at least three distinct training visits and a separate holdout")
    start = time.monotonic()
    iers.conf.auto_download = False
    explicit = load_module(BASE / "solution/analyze.py", "v3_astropy_clock")
    pindep = None
    if args.pint:
        sys.path.insert(0, str(BASE / "tests"))
        pindep = load_module(BASE / "tests/grade.py", "v3_pint_clock")
    visits, manifest = {}, []
    for obsid in (*train, args.holdout):
        visits[obsid], info = archive_visit(args.data, obsid, (100, 650), explicit, pindep)
        manifest.append(info)
        print(json.dumps(info), flush=True)
    data = evaluate(visits, train)
    data.update(epoch_tdb_mjd=EPOCH, selection_pi_half_open=[100, 650], inputs=manifest,
                analysis_seconds=time.monotonic()-start, training=list(train), holdout=args.holdout)
    args.out.write_text(json.dumps(data, indent=2) + "\n")
    for label in ("best", "next_distinct_peak", "radio_prior_only", "best_sampled_no_drift"):
        row = data[label]
        print(label, row["frequency_hz"], row["derivative_hz_per_s"], row["fit_power"],
              row["observations"][args.holdout]["relative_phase_cycles"], flush=True)


if __name__ == "__main__":
    main()
