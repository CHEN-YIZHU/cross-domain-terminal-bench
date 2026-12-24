#!/usr/bin/env python
"""Reusable offline timing reduction of a NICER event list.

Reads a NICER EVENTS/GTI event file, an ORBIT file and a JSON configuration,
performs barycentering with a local JPL DE421 kernel, runs a two-harmonic
(Z^2_2) frequency search, folds the photons and integrates the exposure
over the union of the barycentric GTIs.
"""

import argparse
import json
import os
import warnings

import numpy as np
from astropy.io import fits
from astropy.time import Time, TimeDelta
import astropy.units as u
from astropy.coordinates import (solar_system_ephemeris,
                                 get_body_barycentric_posvel,
                                 get_body_barycentric)
from scipy.interpolate import InterpolatedUnivariateSpline

warnings.filterwarnings("ignore")

C_LIGHT = 299792458.0                     # m / s
AU = 1.495978707e11                       # m
TSUN = 4.92549094830932e-06               # GM_sun / c^3 in seconds (PINT value)
MJD_EPOCH0 = 56658.0                      # MJD reference of both FITS files


# --------------------------------------------------------------------------
# FITS helpers
# --------------------------------------------------------------------------
def find_file(data_dir, *candidates, patterns=()):
    for c in candidates:
        p = os.path.join(data_dir, c)
        if os.path.exists(p):
            return p
    import glob
    for pat in patterns:
        hits = sorted(glob.glob(os.path.join(data_dir, pat)))
        if hits:
            return hits[0]
    raise FileNotFoundError("none of %s found in %s" % (candidates, data_dir))


def load_events(path):
    with fits.open(path) as hdul:
        hdr = hdul["EVENTS"].header
        ev = hdul["EVENTS"].data
        ghdr = hdul["GTI"].header
        gt = hdul["GTI"].data
        time = np.array(ev["TIME"], dtype=np.float64)
        pi = np.array(ev["PI"], dtype=np.int64)
        gstart = np.array(gt["START"], dtype=np.float64)
        gstop = np.array(gt["STOP"], dtype=np.float64)
        ra = float(hdr["RA_OBJ"])
        dec = float(hdr["DEC_OBJ"])
        hdrs = [(hdr, ev), (ghdr, gt)]
        timezeros = [h["TIMEZERO"] if "TIMEZERO" in h else 0.0 for h, _ in hdrs]
        mjdref = hdr["MJDREFI"] + hdr["MJDREFF"]
    return dict(time=time, pi=pi, gstart=gstart, gstop=gstop,
                timezero_ev=float(timezeros[0]), timezero_gti=float(timezeros[1]),
                mjdref=mjdref, ra=ra, dec=dec)


def load_orbit(path):
    with fits.open(path) as hdul:
        hdr = hdul["ORBIT"].header
        orb = hdul["ORBIT"].data
        mjdref = hdr["MJDREFI"] + hdr["MJDREFF"]
        tzero = hdr["TIMEZERO"] if "TIMEZERO" in hdr else 0.0
        t = np.array(orb["TIME"], dtype=np.float64) + float(tzero)
        x = np.array(orb["X"], dtype=np.float64)
        y = np.array(orb["Y"], dtype=np.float64)
        z = np.array(orb["Z"], dtype=np.float64)
    mjd = mjdref + t / 86400.0
    order = np.argsort(mjd, kind="stable")
    mjd, x, y, z = mjd[order], x[order], y[order], z[order]
    # drop duplicated times, keep the first
    keep = np.concatenate(([True], np.diff(mjd) > 0.0))
    mjd, x, y, z = mjd[keep], x[keep], y[keep], z[keep]
    return mjd, x, y, z


# --------------------------------------------------------------------------
# Barycentering
# --------------------------------------------------------------------------
class Barycenter:
    """Convert native TT mission seconds to TDB seconds from an epoch."""

    def __init__(self, mjdref, ra_deg, dec_deg, orbit, epoch_mjd, de421_path,
                 chunk=200000):
        self.mjdref = mjdref
        self.epoch = epoch_mjd
        self.chunk = chunk
        solar_system_ephemeris.set(de421_path)
        ra = np.deg2rad(ra_deg)
        dec = np.deg2rad(dec_deg)
        self.unit = np.array([np.cos(dec) * np.cos(ra),
                              np.cos(dec) * np.sin(ra),
                              np.sin(dec)])
        mjd_orb, x, y, z = orbit
        # cubic spline (PINT/tempo convention) in mission TT time
        self.spl = [InterpolatedUnivariateSpline(mjd_orb, c, ext="extrapolate")
                    for c in (x, y, z)]

    def sc_pos(self, tt_mjd):
        return np.array([s(tt_mjd) for s in self.spl])       # (3, N) metres

    def __call__(self, t_mission):
        t_mission = np.atleast_1d(np.asarray(t_mission, dtype=np.float64))
        out = np.empty(len(t_mission), dtype=np.float64)
        n = len(t_mission)
        nch = max(1, int(self.chunk))
        for i0 in range(0, n, nch):
            sl = slice(i0, min(i0 + nch, n))
            out[sl] = self._one(t_mission[sl])
        return out

    def _one(self, t_mission):
        t0 = Time(MJD_EPOCH0, self.mjdref - MJD_EPOCH0, format="mjd", scale="tt")
        tt = t0 + TimeDelta(t_mission, format="sec", scale="tt")
        tdb = tt.tdb

        # spacecraft position (GCRS, metres) from the orbit table
        sc = self.sc_pos(tt.mjd)

        # Earth barycentric position / velocity (metres, m/s)
        epos, evel = get_body_barycentric_posvel("earth", tdb)
        epos = np.asarray(epos.xyz.to(u.m).value)
        evel = np.asarray(evel.xyz.to(u.m / u.s).value)

        ssb_obs = epos + sc                       # SSB -> observatory

        # seconds since the epoch, in geocentric TDB
        epoch_tdb = Time(self.epoch, format="mjd", scale="tdb")
        dt = (tdb - epoch_tdb).sec

        # relativistic (spacecraft motion) term r.v/c^2
        rv = np.sum(sc * evel, axis=0) / C_LIGHT ** 2

        # geometric (Roemer) delay, plus signs as in PINT/TEMPO2
        roemer = np.sum(ssb_obs * self.unit[:, None], axis=0) / C_LIGHT

        # solar Shapiro delay
        sun_pos = np.asarray(get_body_barycentric("sun", tdb).xyz.to(u.m).value)
        obs_sun = sun_pos - ssb_obs
        r = np.sqrt(np.sum(obs_sun ** 2, axis=0))
        rcos = np.sum(obs_sun * self.unit[:, None], axis=0)
        shapiro = -2.0 * TSUN * np.log((r - rcos) / AU)

        return dt + rv + roemer - shapiro


# --------------------------------------------------------------------------
# Statistics and exposure
# --------------------------------------------------------------------------
def z2_statistic(t, freqs, nc=2, chunk=8):
    """Two-harmonic Z^2 statistic on a frequency grid.

    t: barycentric seconds (float64), freqs: array of frequencies in Hz.
    """
    t = np.asarray(t, dtype=np.float64)
    freqs = np.asarray(freqs, dtype=np.float64)
    power = np.zeros(len(freqs), dtype=np.float64)
    n = float(len(t))
    if n == 0 or len(freqs) == 0:
        return power
    for i0 in range(0, len(freqs), chunk):
        fs = freqs[i0:i0 + chunk]
        # shape (nchunk, N) complex exponential of the fundamental
        phi = 2.0 * np.pi * fs[:, None] * t[None, :]
        e1 = np.exp(1j * phi)
        tot = np.abs(e1.sum(axis=1)) ** 2
        if nc >= 2:
            e2 = e1 * e1
            tot += np.abs(e2.sum(axis=1)) ** 2
        for k in range(3, nc + 1):
            ek = e1 ** k
            tot += np.abs(ek.sum(axis=1)) ** 2
        power[i0:i0 + chunk] = 2.0 / n * tot
    return power


def merge_intervals(a):
    """Return chronological, non-overlapping union of half-open [start, stop)."""
    a = np.asarray(a, dtype=np.float64)
    if a.ndim != 2 or len(a) == 0:
        return a.reshape(-1, 2)
    order = np.argsort(a[:, 0], kind="stable")
    a = a[order]
    out = [a[0].copy()]
    for s, e in a[1:]:
        if s <= out[-1][1]:
            if e > out[-1][1]:
                out[-1][1] = e
        else:
            out.append(np.array([s, e], dtype=np.float64))
    return np.asarray(out, dtype=np.float64)


def exposure_by_phase(bary_gti, freq, nbins):
    """Barycentric exposure (s) per equal phase bin over the union of GTIs."""
    edges = np.arange(nbins + 1, dtype=np.float64) / nbins
    width = 1.0 / nbins
    expo = np.zeros(nbins, dtype=np.float64)
    inv_f = 1.0 / freq
    segs = merge_intervals(bary_gti)
    for t0, t1 in segs:
        dt = t1 - t0
        if not np.isfinite(dt) or dt <= 0.0:
            continue
        p0 = np.mod(freq * t0, 1.0)
        cycles = freq * dt
        nfull = np.floor(cycles)
        rem = cycles - nfull
        # whole cycles are spread uniformly over the bins
        expo += nfull * width * inv_f
        if rem > 0.0:
            end = p0 + rem
            if end <= 1.0:
                lo = np.maximum(p0, edges[:-1])
                hi = np.minimum(end, edges[1:])
                ov = np.clip(hi - lo, 0.0, None)
            else:
                lo = np.maximum(p0, edges[:-1])
                hi = np.minimum(1.0, edges[1:])
                ov = np.clip(hi - lo, 0.0, None)
                over = end - 1.0
                lo2 = edges[:-1]
                hi2 = np.minimum(over, edges[1:])
                ov = ov + np.clip(hi2 - lo2, 0.0, None)
            expo += ov * inv_f
    return expo


# --------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--config", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    with open(args.config) as fh:
        cfg = json.load(fh)

    events_file = find_file(args.data, "crab.detector00.fits.gz",
                            "crab.detector00.fits", "events.fits.gz", "events.fits",
                            patterns=("*.detector00.fits*", "*event*.fits*", "*.evt*"))
    orbit_file = find_file(args.data, "crab.orbit.fits.gz", "crab.orbit.fits",
                           "orbit.fits.gz", "orbit.fits",
                           patterns=("*.orbit.fits*", "*orb*.fits*"))
    de421 = find_file(args.data, "de421.bsp",
                      patterns=("*.bsp", "de*.bsp"))

    ev = load_events(events_file)
    orbit = load_orbit(orbit_file)

    window = np.asarray(cfg["tt_window"], dtype=np.float64)
    pi_lo, pi_hi = (float(x) for x in cfg["pi_range"])
    epoch = float(cfg["epoch_tdb_mjd"])
    fgrid = [float(x) for x in cfg["frequency_grid"]]
    nbins = int(cfg["phase_bins"])
    band_edges = np.asarray(cfg["band_edges_pi"], dtype=np.float64)

    # ---------------- selection --------------------------------------
    t_tt = ev["time"] + ev["timezero_ev"]
    pi = ev["pi"]
    sel = (t_tt >= window[0]) & (t_tt < window[1]) & (pi >= pi_lo) & (pi < pi_hi)
    rows = np.nonzero(sel)[0]
    t_sel = t_tt[sel]
    pi_sel = pi[sel]

    # ---------------- GTIs clipped against the window ------------------
    gstart = ev["gstart"] + ev["timezero_gti"]
    gstop = ev["gstop"] + ev["timezero_gti"]
    lo = np.maximum(gstart, window[0])
    hi = np.minimum(gstop, window[1])
    keep = hi > lo
    tt_gti = np.column_stack([lo[keep], hi[keep]])
    order = np.argsort(tt_gti[:, 0], kind="stable")
    tt_gti = tt_gti[order]

    # ---------------- barycentering ------------------------------------
    bary = Barycenter(ev["mjdref"], ev["ra"], ev["dec"], orbit, epoch, de421)
    bary_time = bary(t_sel) if len(t_sel) else np.zeros(0, dtype=np.float64)
    bary_gti = bary(tt_gti.ravel()).reshape(-1, 2).astype(np.float64) \
        if len(tt_gti) else np.zeros((0, 2), dtype=np.float64)

    # ---------------- frequency search ---------------------------------
    nf, step, npt = fgrid[0], fgrid[1], int(fgrid[2])
    freqs = nf + step * np.arange(npt, dtype=np.float64)
    if len(bary_time):
        # subtract a common offset for numerical convenience (power unchanged)
        tref = bary_time - bary_time[0]
    else:
        tref = bary_time
    power = z2_statistic(tref, freqs)
    best_index = int(np.argmax(power)) if len(power) else 0
    best_f = float(freqs[best_index]) if len(power) else 0.0

    # ---------------- folding / counts --------------------------------
    nbands = max(len(band_edges) - 1, 0)
    counts = np.zeros((nbands, nbins), dtype=np.int64)
    exposure = np.zeros(nbins, dtype=np.float64)
    if len(bary_time) and best_f > 0.0:
        phase = np.mod(best_f * bary_time, 1.0)
        idx = np.floor(phase * nbins).astype(np.int64)
        idx = np.clip(idx, 0, nbins - 1)
        for b in range(nbands):
            bsel = (pi_sel >= band_edges[b]) & (pi_sel < band_edges[b + 1])
            counts[b] = np.bincount(idx[bsel], minlength=nbins)[:nbins]
    if len(bary_gti) and best_f > 0.0:
        exposure = exposure_by_phase(bary_gti, best_f, nbins)

    np.savez(
        args.out,
        rows=np.asarray(rows, dtype=np.int64),
        tt_gti=np.asarray(tt_gti, dtype=np.float64),
        bary_time=np.asarray(bary_time, dtype=np.float64),
        bary_gti=np.asarray(bary_gti, dtype=np.float64),
        power=np.asarray(power, dtype=np.float64),
        best_index=np.int64(best_index),
        counts=np.asarray(counts, dtype=np.int64),
        exposure=np.asarray(exposure, dtype=np.float64),
    )


if __name__ == "__main__":
    main()
