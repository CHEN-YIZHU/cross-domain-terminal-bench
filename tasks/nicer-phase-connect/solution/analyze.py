"""Reference NICER visit reduction and coherent quadratic phase search."""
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
from scipy.optimize import minimize

C = 299792458.0
AU = 149597870700.0
SUN_TIME = 4.925490947e-6


def met(values, header):
    return np.asarray(values, dtype=np.float64) + header.get("TIMEZERO", 0.0)


def coordinate_clock(values, header, orbit_path, kernel, epoch):
    with fits.open(orbit_path) as fits_file:
        orbit = fits_file["ORBIT"]
        positions = np.column_stack([orbit.data[name] for name in ("X", "Y", "Z")])
        spacecraft = CubicSpline(met(orbit.data["TIME"], orbit.header), positions)(values)
    tt = Time(header["MJDREFI"], header["MJDREFF"] + values / 86400, format="mjd", scale="tt")
    tdb = tt.tdb
    earth, velocity = get_body_barycentric_posvel("earth", tdb, ephemeris=str(kernel))
    sun, _ = get_body_barycentric_posvel("sun", tdb, ephemeris=str(kernel))
    observer = earth.xyz.to_value(u.m).T + spacecraft
    sun_relative = sun.xyz.to_value(u.m).T - observer
    ra, dec = np.deg2rad([header["RA_OBJ"], header["DEC_OBJ"]])
    direction = np.array([np.cos(dec)*np.cos(ra), np.cos(dec)*np.sin(ra), np.sin(dec)])
    solar = -2 * SUN_TIME * np.log((np.linalg.norm(sun_relative, axis=1) - sun_relative @ direction) / AU)
    einstein = np.einsum("ij,ij->i", spacecraft, velocity.xyz.to_value(u.m/u.s).T) / C**2
    return (tdb - Time(epoch, format="mjd", scale="tdb")).sec + observer @ direction / C + einstein - solar


def load_visit(data, obsid, pi_range, epoch):
    with fits.open(data / f"{obsid}.events.fits.gz", memmap=False) as hdus:
        events, gtis = hdus["EVENTS"], hdus["GTI"]
        starts, stops = met(gtis.data["START"], gtis.header), met(gtis.data["STOP"], gtis.header)
        t = met(events.data["TIME"], events.header)
        location = np.searchsorted(starts, t, side="right") - 1
        pi = events.data["PI"]
        selected = (location >= 0) & (t < stops[location]) & (pi >= pi_range[0]) & (pi < pi_range[1])
        bary = coordinate_clock(t[selected], events.header, data / f"{obsid}.orb.gz",
                                 (data / "de421.bsp").resolve(), epoch)
        return bary, float((stops - starts).sum())


def phase_model(times, f, fdot):
    return np.exp(2j * np.pi * np.remainder(f * times + 0.5 * fdot * times**2, 1.0))


def coherent_fit(times, f_range, d_range):
    center = np.array([np.mean(f_range), np.mean(d_range)])
    scale = np.array([1e-5, 1e-10])
    full_bounds = (np.column_stack((f_range, d_range)) - center) / scale
    labels, inverse = np.unique(np.floor(times / 16).astype(np.int64), return_inverse=True)
    knot = (labels + 0.5) * 16
    base = phase_model(times, *center)
    xs = np.linspace(*full_bounds[:, 0], 241)
    ys = np.linspace(*full_bounds[:, 1], 111)
    approximate = np.zeros((len(xs), len(ys)))
    for harmonic in (1, 2):
        wave = base**harmonic
        moments = np.bincount(inverse, weights=wave.real) + 1j*np.bincount(inverse, weights=wave.imag)
        x_phases = np.exp(2j*np.pi*harmonic*scale[0]*np.outer(xs, knot))
        y_phases = np.exp(1j*np.pi*harmonic*scale[1]*np.outer(knot**2, ys))
        approximate += abs((x_phases * moments) @ y_phases)**2
    basis = 2 * np.pi * np.array([times * scale[0], 0.5 * times**2 * scale[1]])

    def objective(delta):
        wave = base * np.exp(1j * (delta @ basis))
        second = wave**2
        a, b = wave.sum(), second.sum()
        grad = 4 / len(wave) * np.real(a.conjugate() * (1j * (basis @ wave))
                                      + b.conjugate() * (2j * (basis @ second)))
        return -float(2 / len(wave) * (abs(a)**2 + abs(b)**2)), -grad

    distinct = []
    best = None
    radius = 2 * np.array([xs[1]-xs[0], ys[1]-ys[0]])
    for rank in np.argsort(approximate, axis=None)[::-1]:
        i, j = np.unravel_index(rank, approximate.shape)
        if any(abs(i-a) <= 6 and abs(j-b) <= 6 for a, b in distinct):
            continue
        distinct.append((i, j))
        seed = np.array([xs[i], ys[j]])
        lower, upper = np.maximum(full_bounds[0], seed-radius), np.minimum(full_bounds[1], seed+radius)
        result = minimize(objective, seed, jac=True, bounds=list(zip(lower, upper)), method="L-BFGS-B",
                          options={"maxiter": 35, "ftol": 1e-11})
        if best is None or result.fun < best.fun:
            best = result
        if len(distinct) == 8:
            break
    return center + scale*best.x


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    iers.conf.auto_download = False
    cfg = json.loads(args.config.read_text())
    visits = {obsid: load_visit(args.data, obsid, cfg["pi_range"], cfg["epoch_tdb_mjd"])
              for obsid in cfg["visits"]}
    all_times = np.concatenate([value[0] for value in visits.values()])
    f, fdot = coherent_fit(all_times, cfg["frequency_range_hz"], cfg["derivative_range_hz_per_s"])
    reports = {}
    sums = np.zeros(2, dtype=complex)
    for obsid, (t, exposure) in visits.items():
        wave = phase_model(t, f, fdot)
        z = [wave.mean(), (wave**2).mean()]
        sums += np.asarray(z) * len(t)
        reports[obsid] = {"events": len(t), "tt_exposure_s": exposure, "tdb_probes_s": t[[0,len(t)//2,-1]].tolist(),
                          "mean_h1": [float(z[0].real), float(z[0].imag)],
                          "mean_h2": [float(z[1].real), float(z[1].imag)]}
    args.out.write_text(json.dumps({"frequency_hz": float(f), "derivative_hz_per_s": float(fdot),
                                    "coherent_power": float(2 / len(all_times) * np.sum(abs(sums)**2)),
                                    "visits": reports}, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()


