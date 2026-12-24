"""Reference reduction using Astropy, DE421, and explicit observer corrections."""
import argparse
import json
from pathlib import Path

from astropy import units as u
from astropy.coordinates import get_body_barycentric_posvel
from astropy.io import fits
from astropy.time import Time
from astropy.utils import iers
import numpy as np
from scipy.interpolate import CubicSpline

C = 299792458.0
AU = 149597870700.0
SUN_TIME = 4.925490947e-6


def met(values, header):
    return np.asarray(values, dtype=np.float64) + header.get("TIMEZERO", 0.0)


def coordinate_clock(values, header, orbit_path, kernel, epoch):
    import io
    from loguru import logger
    from pint.models import get_model
    from pint.observatory.satellite_obs import get_satellite_observatory
    from pint.toa import get_TOAs_array
    logger.remove()
    obs = "NICER-V3-direct-capacity"
    get_satellite_observatory(obs, str(orbit_path), apply_gps2utc=False, overwrite=True)
    model = get_model(io.StringIO(
        "PSR J0534+2200\nRAJ 05:34:31.9392\nDECJ +22:00:52.164\n"
        "F0 29.64\nPEPOCH 57970\nEPHEM DE421\nCLOCK TT(TAI)\nUNITS TDB\n"))
    tt = Time(header["MJDREFI"], header["MJDREFF"] + values / 86400, format="mjd", scale="tt")
    toas = get_TOAs_array(tt, obs=obs, ephem=str(kernel), include_bipm=False, planets=False, model=model)
    return np.asarray((model.get_barycentric_toas(toas).to_value(u.d) -
                       np.longdouble(epoch)) * 86400, dtype=np.float64)


def exposure_by_phase(intervals, frequency, bins):
    # The primitive counts cycles' worth of time in each bin up to x cycles,
    # valid for negative x as well as positive x.
    def primitive(x):
        integer = np.floor(x).astype(np.int64)
        remainder = (x - integer)[:, None]
        edges = np.arange(bins) / bins
        return integer[:, None] / bins + np.clip(remainder - edges, 0, 1 / bins)

    cycles = intervals * frequency
    return (primitive(cycles[:, 1]) - primitive(cycles[:, 0])).sum(axis=0) / frequency


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    iers.conf.auto_download = False
    config = json.loads(args.config.read_text())
    low, high = config["tt_window"]
    pi_low, pi_high = config["pi_range"]
    with fits.open(args.data / "crab.detector00.fits.gz") as hdus:
        events, gti = hdus["EVENTS"], hdus["GTI"]
        t = met(events.data["TIME"], events.header)
        pi = events.data["PI"]
        starts = np.maximum(low, met(gti.data["START"], gti.header))
        stops = np.minimum(high, met(gti.data["STOP"], gti.header))
        keeps = starts < stops
        starts, stops = starts[keeps], stops[keeps]
        idx = np.searchsorted(starts, t, side="right") - 1
        rows = np.flatnonzero((idx >= 0) & (t < stops[idx]) & (pi_low <= pi) & (pi < pi_high))
        tt_gti = np.column_stack([starts, stops])
        corrected = coordinate_clock(
            np.concatenate([t[rows], tt_gti.ravel()]), events.header,
            args.data / "crab.orbit.fits.gz", (args.data / "de421.bsp").resolve(),
            config["epoch_tdb_mjd"],
        )
    bary_time = corrected[:len(rows)]
    bary_gti = corrected[len(rows):].reshape(-1, 2)
    start, step, count = config["frequency_grid"]
    frequencies = start + step * np.arange(count)
    power = np.empty(count)
    for i, frequency in enumerate(frequencies):
        phasors = np.exp(2j * np.pi * (bary_time - bary_time[0]) * frequency)
        power[i] = 2 * (abs(phasors.sum())**2 + abs((phasors**2).sum())**2) / len(rows)
    best_index = np.argmax(power)
    frequency = frequencies[best_index]
    bins = config["phase_bins"]
    phases = np.mod(bary_time * frequency, 1)
    band_edges = config["band_edges_pi"]
    counts = np.histogram2d(pi[rows], phases, bins=[band_edges, np.linspace(0, 1, bins + 1)])[0].astype(int)
    np.savez(args.out, rows=rows, tt_gti=tt_gti, bary_time=bary_time, bary_gti=bary_gti,
             power=power, best_index=best_index, counts=counts,
             exposure=exposure_by_phase(bary_gti, frequency, bins))


if __name__ == "__main__":
    main()
