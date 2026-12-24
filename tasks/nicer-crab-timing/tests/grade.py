"""Grade a cleanly rerun NICER reduction using PINT plus independent statistics."""
import io
import json
import math
import os
from pathlib import Path
import tempfile
import zipfile

from astropy import units as u
from astropy.io import fits
from astropy.time import Time
from astropy.utils import iers
from loguru import logger
import numpy as np
from pint.models import get_model
from pint.observatory.satellite_obs import get_satellite_observatory
from pint.toa import get_TOAs_array
from scipy.interpolate import CubicSpline

from common import child, result, submission

DATA = Path("/app/data")
CLOCK_TOLERANCE = 5e-6
NAMES = {"rows", "tt_gti", "bary_time", "bary_gti", "power", "best_index", "counts", "exposure"}


def reference_clock(header, starts, stops):
    """Interpolate the smooth PINT correction, preserving the local time at each event."""
    iers.conf.auto_download = False
    logger.remove()
    name = "NICER-V3-reference"
    get_satellite_observatory(name, str(DATA / "crab.orbit.fits.gz"),
                              apply_gps2utc=False, overwrite=True)
    model = get_model(io.StringIO(
        "PSR J0534+2200\nRAJ 05:34:31.9392\nDECJ +22:00:52.164\n"
        "F0 29.64\nPEPOCH 57970\nEPHEM DE421\nCLOCK TT(TAI)\nUNITS TDB\n"
    ))
    assert abs(model.RAJ.quantity.to_value(u.deg) - header["RA_OBJ"]) < 1e-8
    assert abs(model.DECJ.quantity.to_value(u.deg) - header["DEC_OBJ"]) < 1e-8

    def pint_clock(met):
        tt = Time(header["MJDREFI"], header["MJDREFF"] + met / 86400, scale="tt", format="mjd")
        times = get_TOAs_array(tt, obs=name, ephem=str(DATA / "de421.bsp"),
                              include_bipm=False, planets=False, model=model)
        return (model.get_barycentric_toas(times).to_value(u.d) -
                np.longdouble("57970")) * 86400

    with fits.open(DATA / "crab.orbit.fits.gz") as hdus:
        orbit = hdus["ORBIT"]
        met = orbit.data["TIME"] + orbit.header["TIMEZERO"]
    segments = np.split(met, np.flatnonzero(np.diff(met) > 120) + 1)
    interpolators = []
    for segment in segments:
        covered = (starts >= segment[0]) & (stops <= segment[-1])
        if not covered.any():
            continue
        lo, hi = float(starts[covered].min()), float(stops[covered].max())
        knots = np.linspace(lo, hi, int(np.ceil(hi-lo)) + 1)
        spline = CubicSpline(knots, pint_clock(knots) - (knots - lo))
        midpoints = (knots[1:] + knots[:-1])[::47] / 2
        error = np.max(np.abs(pint_clock(midpoints) - ((midpoints - lo) + spline(midpoints))))
        if error > 5e-7:
            raise RuntimeError(f"PINT interpolation cross-check failed: {error:.3g} seconds")
        print("PINT interpolation midpoint max error (s)", float(error), flush=True)
        interpolators.append((lo, hi, spline))

    def corrected(met, epoch):
        result = np.full(met.shape, np.nan)
        for lo, hi, spline in interpolators:
            inside = (met >= lo) & (met <= hi)
            result[inside] = (met[inside] - lo) + spline(met[inside]) + (57970 - epoch) * 86400
        if not np.isfinite(result).all():
            raise RuntimeError("requested time outside supported orbit segments")
        return result

    return corrected


def read_product(path):
    raw = submission(path, 16 * 1024**2)
    if raw is None:
        raise ValueError("missing or oversized artifact")
    with zipfile.ZipFile(io.BytesIO(raw)) as zipped:
        entries = zipped.infolist()
        if len(entries) != len(NAMES) or {e.filename for e in entries} != {n+".npy" for n in NAMES}:
            raise ValueError("unexpected archive members")
        if sum(e.file_size for e in entries) > 12 * 1024**2:
            raise ValueError("oversized arrays")
        for entry in entries:
            with zipped.open(entry) as member:
                version = np.lib.format.read_magic(member)
                readers = {(1, 0): np.lib.format.read_array_header_1_0,
                           (2, 0): np.lib.format.read_array_header_2_0}
                if version not in readers:
                    raise ValueError("unsupported NPY header version")
                shape, _, dtype = readers[version](member, max_header_size=4096)
                if dtype.kind not in "fiu" or len(shape) > 2:
                    raise ValueError("unsupported numeric array")
                if math.prod(shape) * dtype.itemsize != entry.file_size - member.tell():
                    raise ValueError("array shape and payload size disagree")
    with np.load(io.BytesIO(raw), allow_pickle=False) as opened:
        return {n: opened[n] for n in NAMES}


def phase_exposure(gtis, freq, bins):
    # Partition each interval at all intervening phase-bin boundaries.
    result = np.zeros(bins)
    for start, stop in gtis:
        origin, end = np.array([start, stop]) * (freq * bins)
        edges = np.concatenate(([origin], np.arange(np.floor(origin)+1, end), [end]))
        widths = np.diff(edges)
        cells = np.floor(edges[:-1] + widths / 2).astype(np.int64) % bins
        result += np.bincount(cells, weights=widths, minlength=bins)
    return result / (freq * bins)


def grade():
    raw = submission("/app/analyze.py")
    if raw is None:
        return [{"name": "source artifact", "group": "submission", "passed": False}]
    with fits.open(DATA / "crab.detector00.fits.gz") as f:
        ev, gt = f["EVENTS"], f["GTI"]
        met = ev.data["TIME"] + ev.header["TIMEZERO"]
        pi = ev.data["PI"].copy()
        starts = gt.data["START"] + gt.header["TIMEZERO"]
        stops = gt.data["STOP"] + gt.header["TIMEZERO"]
        clock = reference_clock(ev.header, starts, stops)
    public = json.loads((DATA / "observation.json").read_text())
    configs = {
        "public": public,
        "early_soft": {**public, "tt_window": [113425500.25, 113429101.75],
                       "pi_range": [80, 420], "band_edges_pi": [80, 143, 239, 420],
                       "phase_bins": 19, "frequency_grid": [29.6381, 0.000065, 53],
                       "epoch_tdb_mjd": 57970.75},
        "late_hard": {**public, "tt_window": [113428423.625, 113431025.125],
                      "pi_range": [225, 1111], "band_edges_pi": [225, 397, 666, 1111],
                      "phase_bins": 27, "frequency_grid": [29.6383, 0.000049, 66],
                      "epoch_tdb_mjd": 57970.84},
    }
    checks = []
    for name, config in configs.items():
        def check(group, passed, **details):
            checks.append({"name": name + "-" + group, "group": group, "passed": bool(passed), **details})

        with tempfile.TemporaryDirectory(prefix="nicer-v3-") as tmp:
            root = Path(tmp)
            root.chmod(0o755)
            path = root / "analyze.py"
            path.write_bytes(raw)
            params = root / "config.json"
            params.write_text(json.dumps(config))
            scratch = root / "scratch"
            scratch.mkdir()
            os.chown(scratch, 65534, 65534)
            candidate = scratch / "product.npz"
            rc, stdout, stderr = child(
                [str(path), "--data", str(DATA), "--config", str(params), "--out", str(candidate)],
                cwd=scratch, scratch=scratch, timeout=210)
            (Path("/logs/verifier") / (name + ".stdout")).write_bytes(stdout)
            (Path("/logs/verifier") / (name + ".stderr")).write_bytes(stderr)
            try:
                if rc:
                    raise ValueError(f"nonzero exit {rc}")
                out = read_product(candidate)
            except (ValueError, OSError, EOFError, zipfile.BadZipFile) as error:
                for group in ("format", "selection", "clock", "period_search", "counts", "exposure"):
                    check(group, False, detail=str(error))
                continue

        lo, hi = config["tt_window"]
        pi_lo, pi_hi = config["pi_range"]
        clipped = [(max(a, lo), min(b, hi)) for a, b in zip(starts, stops)
                   if max(a, lo) < min(b, hi)]
        gtis = np.asarray(clipped)
        mask = np.zeros(len(met), dtype=bool)
        for a, b in gtis:
            first, last = np.searchsorted(met, [a, b], side="left")
            mask[first:last] = True
        rows = np.flatnonzero(mask & (pi >= pi_lo) & (pi < pi_hi))
        expected_t = clock(met[rows], config["epoch_tdb_mjd"])
        expected_intervals = clock(gtis, config["epoch_tdb_mjd"])
        f0, step, n = config["frequency_grid"]
        bins = config["phase_bins"]
        bands = config["band_edges_pi"]
        shape = {"rows": rows.shape, "tt_gti": gtis.shape, "bary_time": rows.shape,
                 "bary_gti": gtis.shape, "power": (n,), "best_index": (),
                 "counts": (len(bands)-1, bins), "exposure": (bins,)}
        integer = {"rows", "best_index", "counts"}
        valid = all(
            x.shape == shape[key] and (x.dtype.kind in "iu" if key in integer else x.dtype.kind == "f")
            and np.isfinite(x).all() for key, x in out.items()
        )
        check("format", valid)
        if not valid:
            for group in ("selection", "clock", "period_search", "counts", "exposure"):
                check(group, False)
            continue
        selected = np.array_equal(rows, out["rows"]) and np.allclose(gtis, out["tt_gti"], atol=1e-7, rtol=0)
        check("selection", selected, events=len(rows), intervals=len(gtis), native_exposure_s=float(np.diff(gtis).sum()))
        error = float(max(np.max(np.abs(expected_t - out["bary_time"])),
                          np.max(np.abs(expected_intervals - out["bary_gti"]))))
        check("clock", error <= CLOCK_TOLERANCE, max_error_s=error)
        frequencies = f0 + step * np.arange(n)
        powers = []
        # Compute diagnostics from the candidate clock only where its timestamps
        # are physically sane. Absurd but finite inputs must not overflow the judge.
        event_clock = out["bary_time"] if error < 0.1 else expected_t
        for frequency in frequencies:
            angles = (event_clock - event_clock[0]) * (2 * np.pi * frequency)
            c1, s1 = np.cos(angles), np.sin(angles)
            powers.append(2 / len(rows) * (
                c1.sum()**2 + s1.sum()**2 + np.sum(c1*c1-s1*s1)**2 + np.sum(2*c1*s1)**2))
        index = int(np.argmax(powers))
        check("period_search", np.allclose(out["power"], powers, atol=1e-6, rtol=2e-6)
              and int(out["best_index"]) == index,
              expected_frequency_hz=float(frequencies[index]), peak_power=float(powers[index]))
        freq = frequencies[index]
        phase_bin = np.minimum((np.remainder(event_clock * freq, 1) * bins).astype(int), bins - 1)
        energy_bin = np.searchsorted(bands, pi[rows], side="right") - 1
        counts = np.bincount(energy_bin * bins + phase_bin, minlength=(len(bands)-1)*bins).reshape(-1, bins)
        check("counts", np.array_equal(out["counts"], counts), photons=int(counts.sum()))
        mapped = out["bary_gti"]
        sane = np.max(np.abs(mapped - expected_intervals)) <= CLOCK_TOLERANCE
        exposures = phase_exposure(mapped if sane else expected_intervals, freq, bins)
        check("exposure", sane and np.allclose(out["exposure"], exposures, atol=5e-5, rtol=0),
              max_error_s=float(np.max(np.abs(out["exposure"] - exposures))),
              exposure_s=float(exposures.sum()))
    return checks


if __name__ == "__main__":
    # Four quarter cycles spread over four bins, with a negative phase origin.
    assert np.allclose(phase_exposure(np.array([[-0.125, 0.875]]), 1.0, 4), [0.25]*4)
    result(grade())
