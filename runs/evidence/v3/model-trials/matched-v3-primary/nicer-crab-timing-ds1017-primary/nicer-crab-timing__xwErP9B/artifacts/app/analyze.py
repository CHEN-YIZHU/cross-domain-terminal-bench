#!/usr/bin/env python
"""Recover and measure the Crab pulse in a NICER observation.

Offline, response-free event-list reduction:

  * read the FITS EVENTS / GTI extensions in their native TT frame,
  * select photons by half-open PI range and half-open TT observing window,
  * clip the native GTIs against the observing window,
  * barycentre the selected event times and both GTI endpoints with the
    supplied orbit (cubic interpolation), ICRS source coordinates and a
    local JPL ephemeris kernel (geometric delay + spacecraft-Earth
    relativistic term + solar Shapiro delay, no other planets),
  * run a two-harmonic Z^2_2 search on the requested frequency grid,
  * fold at the best grid frequency and accumulate PI-band / phase-bin
    counts and an analytic barycentric exposure per phase bin.

Usage:
    python analyze.py --data DATA_DIR --config observation.json --out out.npz
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import sys

import numpy as np

# Be fully offline: never try to download IERS data.
from astropy.utils import iers

iers.conf.auto_download = False

from astropy.io import fits  # noqa: E402
from astropy.time import Time  # noqa: E402
import astropy.constants as const  # noqa: E402
import astropy.units as u  # noqa: E402
from astropy.coordinates import (  # noqa: E402
    get_body_barycentric_posvel,
    solar_system_ephemeris,
)
from scipy.interpolate import CubicSpline  # noqa: E402


# --------------------------------------------------------------------------
# data discovery / FITS handling
# --------------------------------------------------------------------------
def _ext_names(path):
    try:
        with fits.open(path, memmap=False) as hdul:
            return [hdul[i].name.upper() for i in range(len(hdul))]
    except Exception:
        return []


def find_event_file(data_dir):
    cand = []
    for fn in sorted(glob.glob(os.path.join(data_dir, "*"))):
        if not os.path.isfile(fn):
            continue
        low = fn.lower()
        if not (low.endswith(".fits") or low.endswith(".fits.gz")
                or low.endswith(".fit") or low.endswith(".fit.gz")
                or low.endswith(".fts")):
            continue
        names = _ext_names(fn)
        if "EVENTS" in names and "GTI" in names:
            cand.append(fn)
    if not cand:
        raise RuntimeError("no FITS file with EVENTS and GTI extensions in %s" % data_dir)
    return cand[0]


def find_orbit_file(data_dir):
    cand = []
    for fn in sorted(glob.glob(os.path.join(data_dir, "*"))):
        if not os.path.isfile(fn):
            continue
        low = fn.lower()
        if not (low.endswith(".fits") or low.endswith(".fits.gz")
                or low.endswith(".fit") or low.endswith(".fit.gz")
                or low.endswith(".fts")):
            continue
        if "ORBIT" in _ext_names(fn):
            cand.append(fn)
    if not cand:
        raise RuntimeError("no FITS file with an ORBIT extension in %s" % data_dir)
    return cand[0]


def find_kernel(data_dir):
    cand = sorted(glob.glob(os.path.join(data_dir, "*.bsp")))
    return cand[0] if cand else None


def _hdr_double(hdr, primary_hdr, key, default=None):
    for h in (hdr, primary_hdr):
        if h is not None and key in h:
            try:
                return float(h[key])
            except Exception:
                pass
    if default is not None:
        return default
    raise KeyError(key)


def load_events_and_gti(path):
    with fits.open(path, memmap=False) as hdul:
        primary = hdul[0].header if len(hdul) else None
        ev_hdu = hdul["EVENTS"]
        gti_hdu = hdul["GTI"]
        eh = ev_hdu.header.copy()
        gh = gti_hdu.header.copy()
        t_col = np.array(ev_hdu.data["TIME"], dtype=np.float64)
        try:
            pi_col = np.array(ev_hdu.data["PI"], dtype=np.int64)
        except KeyError:
            pi_col = np.array(ev_hdu.data["PHA"], dtype=np.int64)
        gs = np.array(gti_hdu.data["START"], dtype=np.float64)
        ge = np.array(gti_hdu.data["STOP"], dtype=np.float64)
    tz_ev = _hdr_double(eh, primary, "TIMEZERO", 0.0)
    tz_gti = _hdr_double(gh, primary, "TIMEZERO", 0.0)
    mjdrefi = _hdr_double(eh, primary, "MJDREFI")
    try:
        mjdreff = _hdr_double(eh, primary, "MJDREFF", 0.0)
    except KeyError:
        mjdreff = 0.0
    mjdref = mjdrefi + mjdreff
    ev_time = t_col + tz_ev
    gti_tt = np.column_stack([gs + tz_gti, ge + tz_gti]).astype(np.float64)
    return ev_time, pi_col, gti_tt, mjdref, eh


# --------------------------------------------------------------------------
# barycentring
# --------------------------------------------------------------------------
class Barycenterizer:
    """Solar-system barycentring of spacecraft arrival times.

    Model (matching PINT's satellite handling to well below a microsecond):

        t_bary = TDB(t_TT)
                 + r_sc . v_earth / c^2                  (Einstein / relativistic)
                 - [ -(r_ssb . L)/c ]                    (geometric / Roemer)
                 - Shapiro_sun

    where ``TDB(t_TT)`` already contains the geocentric TDB-TT correction,
    ``r_sc`` is the spacecraft position relative to the geocentre,
    ``r_ssb`` is the spacecraft position relative to the SSB and ``L`` the
    ICRS unit vector towards the source.  All positions are evaluated at the
    (geocentric) TDB time of the observation.
    """

    def __init__(self, orbit_path, mjdref, ra_deg, dec_deg, kernel=None):
        with fits.open(orbit_path, memmap=False) as hdul:
            oh = hdul["ORBIT"].header.copy()
            od = hdul["ORBIT"].data
            ot = np.array(od["TIME"], dtype=np.float64)
            ox = np.array(od["X"], dtype=np.float64)
            oy = np.array(od["Y"], dtype=np.float64)
            oz = np.array(od["Z"], dtype=np.float64)
        tz = 0.0
        if "TIMEZERO" in oh:
            tz = float(oh["TIMEZERO"])
        ot = ot + tz

        # drop duplicated / non-finite entries and sort by time
        good = np.isfinite(ot) & np.isfinite(ox) & np.isfinite(oy) & np.isfinite(oz)
        ot, ox, oy, oz = ot[good], ox[good], oy[good], oz[good]
        order = np.argsort(ot, kind="stable")
        ot, ox, oy, oz = ot[order], ox[order], oy[order], oz[order]
        keep = np.concatenate(([True], np.diff(ot) > 0))
        ot, ox, oy, oz = ot[keep], ox[keep], oy[keep], oz[keep]
        self.orbit_time = ot
        self.spl = {
            "X": CubicSpline(ot, ox),
            "Y": CubicSpline(ot, oy),
            "Z": CubicSpline(ot, oz),
        }

        self.mjdrefi = float(np.floor(mjdref))
        self.mjdreff = float(mjdref - self.mjdrefi)

        ra = np.deg2rad(ra_deg)
        dec = np.deg2rad(dec_deg)
        self.L = np.array([
            np.cos(dec) * np.cos(ra),
            np.cos(dec) * np.sin(ra),
            np.sin(dec),
        ])

        self.kernel = kernel
        if kernel is not None:
            solar_system_ephemeris.set(kernel)
        self.c = const.c.to_value(u.m / u.s)
        self.tsun = (const.GM_sun / const.c ** 3).to_value(u.s)
        self.au = const.au.to_value(u.m)

    def _mjd_tt(self, t_tt):
        """Two-part MJD(TT) from mission seconds, preserving precision."""
        day = t_tt / 86400.0
        return Time(self.mjdrefi, self.mjdreff + day, format="mjd", scale="tt",
                    precision=9)

    @staticmethod
    def _seconds_since(t, epoch_mjd):
        """TDB/TT seconds relative to an MJD epoch, using the two-part JD."""
        jd1 = t.jd1 - (epoch_mjd + 2400000.5)
        return (jd1 + t.jd2) * 86400.0

    def barycenter(self, t_tt, epoch_mjd):
        t_tt = np.atleast_1d(np.asarray(t_tt, dtype=np.float64))
        tt = self._mjd_tt(t_tt)
        tdb = tt.tdb
        base = self._seconds_since(tdb, epoch_mjd)

        sc = np.column_stack([
            self.spl["X"](t_tt),
            self.spl["Y"](t_tt),
            self.spl["Z"](t_tt),
        ])

        epos, evel = get_body_barycentric_posvel("earth", tdb)
        epos = epos.xyz.to_value(u.m).T
        evel = evel.xyz.to_value(u.m / u.s).T
        spos, _ = get_body_barycentric_posvel("sun", tdb)
        spos = spos.xyz.to_value(u.m).T

        r_ssb = epos + sc

        # spacecraft position - earth velocity relativistic term
        corr_rel = (sc * evel).sum(axis=1) / self.c ** 2

        # geometric (Roemer) delay: negative of the projection/c
        geo_delay = -(r_ssb @ self.L) / self.c

        # solar Shapiro delay
        sun_obs = spos - r_ssb
        d = np.sqrt((sun_obs ** 2).sum(axis=1))
        rc = sun_obs @ self.L
        shapiro = -2.0 * self.tsun * np.log((d - rc) / self.au)

        return base + corr_rel - (geo_delay + shapiro)


# --------------------------------------------------------------------------
# timing analysis
# --------------------------------------------------------------------------
def z2_two_harmonic(t, freqs):
    """Z^2_2 statistic on a frequency grid, for *barycentric* seconds."""
    t = np.asarray(t, dtype=np.float64)
    n = t.size
    power = np.empty(len(freqs), dtype=np.float64)
    # subtracting a common time keeps the power identical and the phases small
    dt = t - t[0] if n else t
    two_pi = 2.0 * np.pi
    for i, f in enumerate(freqs):
        phi = two_pi * np.mod(f * dt, 1.0)
        s1 = np.exp(1j * phi)
        s2 = np.exp(2j * phi)
        power[i] = 2.0 / n * (abs(s1.sum()) ** 2 + abs(s2.sum()) ** 2)
    return power


def phase_exposure(bary_gti, freq, nbins):
    """Barycentric seconds spent in each equal phase bin.

    Phase is linear in barycentric time inside each GTI.  Full cycles give
    the same time to every bin; the leftover partial cycle is intersected
    with each bin, accounting for wraps across the 0/1 boundary.
    """
    exposure = np.zeros(nbins, dtype=np.float64)
    if nbins <= 0 or freq == 0:
        return exposure
    seg = np.asarray(bary_gti, dtype=np.float64).reshape(-1, 2)
    seg = seg[np.isfinite(seg).all(axis=1)]
    seg = seg[seg[:, 1] > seg[:, 0]]
    if len(seg) == 0:
        return exposure
    seg = seg[np.argsort(seg[:, 0], kind="stable")]
    merged = [seg[0].copy()]
    for a, b in seg[1:]:
        if a <= merged[-1][1]:
            if b > merged[-1][1]:
                merged[-1][1] = b
        else:
            merged.append(np.array([a, b], dtype=np.float64))

    bins = np.arange(nbins, dtype=np.float64)
    bstart = bins / nbins
    bstop = (bins + 1.0) / nbins

    for a, b in merged:
        cycles = freq * (b - a)
        if cycles <= 0:
            continue
        nfull = np.floor(cycles)
        rem = cycles - nfull
        if nfull > 0:
            exposure += (nfull / freq) / nbins
        if rem > 0:
            lo = np.mod(freq * a, 1.0)
            hi = lo + rem
            # wrap-aware intersection of [lo, hi] with each unit bin
            part0 = np.clip(np.minimum(hi, bstop) - np.maximum(lo, bstart), 0.0, None)
            part1 = np.clip(
                np.minimum(hi, bstop + 1.0) - np.maximum(lo, bstart + 1.0),
                0.0, None,
            )
            exposure += (part0 + part1) / freq
    return exposure


def phase_bin_index(phase, nbins):
    idx = np.floor(np.mod(phase, 1.0) * nbins).astype(np.int64)
    return np.clip(idx, 0, nbins - 1)


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", required=True, help="directory with the FITS data")
    ap.add_argument("--config", required=True, help="JSON configuration file")
    ap.add_argument("--out", required=True, help="output NPZ file")
    args = ap.parse_args(argv)

    with open(args.config) as fh:
        cfg = json.load(fh)

    tt_window = np.asarray(cfg["tt_window"], dtype=np.float64)
    pi_range = np.asarray(cfg["pi_range"], dtype=np.float64)
    epoch_mjd = float(cfg["epoch_tdb_mjd"])
    fgrid = cfg["frequency_grid"]
    phase_bins = int(cfg["phase_bins"])
    band_edges = np.asarray(cfg["band_edges_pi"], dtype=np.float64)

    ev_path = find_event_file(args.data)
    orb_path = find_orbit_file(args.data)
    kernel = find_kernel(args.data)

    ev_time, pi, gti_tt, mjdref, eh = load_events_and_gti(ev_path)

    # --- selection (half-open everywhere) --------------------------------
    w0, w1 = float(tt_window[0]), float(tt_window[1])
    plo, phi_ = float(pi_range[0]), float(pi_range[1])
    sel = (pi >= plo) & (pi < phi_) & (ev_time >= w0) & (ev_time < w1)
    rows = np.nonzero(sel)[0].astype(np.int64)
    t_sel = ev_time[rows]

    # --- clipped GTIs ----------------------------------------------------
    lo = np.maximum(gti_tt[:, 0], w0)
    hi = np.minimum(gti_tt[:, 1], w1)
    keep = hi > lo
    tt_gti = np.column_stack([lo[keep], hi[keep]]).astype(np.float64)
    if len(tt_gti):
        tt_gti = np.column_stack([
            np.minimum(tt_gti[:, 0], tt_gti[:, 1]),
            np.maximum(tt_gti[:, 0], tt_gti[:, 1]),
        ])
        tt_gti = np.ascontiguousarray(
            tt_gti[np.argsort(tt_gti[:, 0], kind="stable")]
        )

    # --- barycentring ----------------------------------------------------
    ra = _hdr_double(eh, None, "RA_OBJ") if "RA_OBJ" in eh else None
    dec = _hdr_double(eh, None, "DEC_OBJ") if "DEC_OBJ" in eh else None
    if ra is None or dec is None:
        with fits.open(ev_path, memmap=False) as hdul:
            ph = hdul[0].header
        ra = float(ph["RA_OBJ"])
        dec = float(ph["DEC_OBJ"])

    bary = Barycenterizer(orb_path, mjdref, ra, dec, kernel=kernel)

    bary_time = bary.barycenter(t_sel, epoch_mjd) if len(t_sel) else np.zeros(0)
    if len(tt_gti):
        flat = bary.barycenter(tt_gti.reshape(-1), epoch_mjd)
        bary_gti = flat.reshape(-1, 2).astype(np.float64)
    else:
        bary_gti = np.zeros((0, 2), dtype=np.float64)

    # --- frequency search ------------------------------------------------
    a, d, ngrid = float(fgrid[0]), float(fgrid[1]), int(fgrid[2])
    freqs = a + d * np.arange(ngrid, dtype=np.float64)
    if len(bary_time):
        power = z2_two_harmonic(bary_time, freqs)
        best_index = int(np.argmax(power))  # first maximum on ties
    else:
        power = np.zeros(ngrid, dtype=np.float64)
        best_index = 0
    fbest = float(freqs[best_index])

    # --- folding ---------------------------------------------------------
    nbins = phase_bins
    nbands = max(len(band_edges) - 1, 0)
    counts = np.zeros((nbands, nbins), dtype=np.int64)
    if len(bary_time):
        phase = np.mod(fbest * bary_time, 1.0)
        pbin = phase_bin_index(phase, nbins)
        pi_sel = pi[rows]
        for b in range(nbands):
            bl = band_edges[b]
            bh = band_edges[b + 1]
            mask = (pi_sel >= bl) & (pi_sel < bh)
            if np.any(mask):
                counts[b] = np.bincount(pbin[mask], minlength=nbins)[:nbins]

    exposure = phase_exposure(bary_gti, fbest, nbins) if len(bary_gti) else \
        np.zeros(nbins, dtype=np.float64)

    out = {
        "rows": rows,
        "tt_gti": np.asarray(tt_gti, dtype=np.float64).reshape(-1, 2),
        "bary_time": np.asarray(bary_time, dtype=np.float64),
        "bary_gti": np.asarray(bary_gti, dtype=np.float64).reshape(-1, 2),
        "power": np.asarray(power, dtype=np.float64),
        "best_index": np.int64(best_index),
        "counts": np.asarray(counts, dtype=np.int64),
        "exposure": np.asarray(exposure, dtype=np.float64),
    }
    np.savez(args.out, **out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
