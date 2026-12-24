#!/usr/bin/env python
"""Offline timing analysis of a NICER event list (Crab pulse recovery).

Steps
-----
1. Read the EVENTS/GTI extensions in the native TT frame (column value +
   TIMEZERO), clip GTIs against the requested TT window and select photons by
   half-open time / PI windows.
2. Barycentre the selected event times and every clipped-GTI endpoint with the
   spacecraft orbit, the ICRS source coordinates and the local DE421 kernel
   (geometric light travel + spacecraft/Earth-velocity relativistic term +
   solar Shapiro delay, TT(TAI), no BIPM/GPS corrections).
3. Search a uniform frequency grid with the two-harmonic Z^2_2 statistic.
4. Fold at the best grid frequency and accumulate PI-band/phase counts plus the
   phase-resolved exposure measured from the union of the mapped GTIs.
"""

import argparse
import glob
import json
import os

import numpy as np
from astropy.coordinates import SkyCoord, get_body_barycentric_posvel, solar_system_ephemeris
from astropy.io import fits
from astropy.time import Time
import astropy.units as u
from scipy.interpolate import InterpolatedUnivariateSpline

C_LIGHT = 299792458.0          # m / s
AU = 149597870700.0            # m
T_SUN = 4.9254909476412675e-6  # GM_sun / c^3 in seconds
SEC_PER_DAY = 86400.0

# Fallback values taken from the FITS headers if a key is somehow missing.
DEFAULT_MJDREFI = 56658
DEFAULT_MJDREFF = 0.000777592592592593
DEFAULT_RA = 83.63308
DEFAULT_DEC = 22.01449


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def find_data_files(data_dir):
    """Locate the event, orbit and ephemeris files inside ``data_dir``."""
    candidates = sorted(glob.glob(os.path.join(data_dir, "*")))
    event_file = None
    orbit_file = None
    kernel_file = None
    for path in candidates:
        low = os.path.basename(path).lower()
        if low.endswith(".bsp"):
            kernel_file = path
            continue
        if not (low.endswith(".fits") or low.endswith(".fits.gz") or low.endswith(".fit")):
            continue
        try:
            with fits.open(path, memmap=False) as hdul:
                names = [h.name.upper() for h in hdul]
        except Exception:
            continue
        if "ORBIT" in names and orbit_file is None:
            orbit_file = path
        elif "EVENTS" in names and event_file is None:
            event_file = path
    return event_file, orbit_file, kernel_file


class Barycenter:
    """Barycentric corrections for the NICER spacecraft from an orbit file."""

    def __init__(self, orbit_path, kernel_path, ra_deg, dec_deg,
                 mjdrefi, mjdreff, tdb_epoch_mjd):
        self.ra = float(ra_deg)
        self.dec = float(dec_deg)
        self.mjdrefi = float(mjdrefi)
        self.mjdreff = float(mjdreff)
        self.kernel = kernel_path

        with fits.open(orbit_path, memmap=False) as hdul:
            hdu = None
            for h in hdul:
                if h.name.upper() == "ORBIT":
                    hdu = h
                    break
            if hdu is None:
                hdu = hdul[1]
            data = hdu.data
            timezero = float(hdu.header.get("TIMEZERO", 0.0) or 0.0)
            ot = np.asarray(data["TIME"], dtype=np.float64) + timezero
            cols = {k: np.asarray(data[k], dtype=np.float64) for k in ("X", "Y", "Z")}
        order = np.argsort(ot, kind="stable")
        ot = ot[order]
        keep = np.concatenate(([True], np.diff(ot) > 0))
        ot = ot[keep]
        self.orbit_time = ot
        self.splines = [
            InterpolatedUnivariateSpline(ot, cols[k][order][keep], ext="extrapolate")
            for k in ("X", "Y", "Z")
        ]

        coord = SkyCoord(self.ra * u.deg, self.dec * u.deg, frame="icrs")
        self.nhat = np.asarray(coord.cartesian.xyz.value, dtype=np.float64)

        # TDB reference epoch (two-part JD for precision)
        epoch = Time(float(tdb_epoch_mjd), format="mjd", scale="tdb")
        self.epoch = epoch
        epoch_tt = epoch.tt
        self._epoch_tt_jd1 = float(epoch_tt._time.jd1)
        self._epoch_tt_jd2 = float(epoch_tt._time.jd2)
        self._epoch_dtdb = float(np.atleast_1d(epoch_tt.delta_tdb_tt)[0])

    # -- TT mission seconds -> astropy Time (TT) ---------------------------
    def tt_time(self, mission_seconds):
        m = np.atleast_1d(np.asarray(mission_seconds, dtype=np.float64))
        return Time(self.mjdrefi, self.mjdreff + m / SEC_PER_DAY,
                    format="mjd", scale="tt")

    def barycentric_seconds(self, mission_seconds, chunk=40000):
        """Return TDB barycentric seconds relative to ``tdb_epoch_mjd``."""
        m = np.atleast_1d(np.asarray(mission_seconds, dtype=np.float64))
        out = np.empty(m.shape, dtype=np.float64)
        solar_system_ephemeris.set(self.kernel)
        for lo in range(0, m.size, chunk):
            hi = min(lo + chunk, m.size)
            out[lo:hi] = self._bary_chunk(m[lo:hi])
        return out

    def _bary_chunk(self, m):
        tt = self.tt_time(m)
        dtdb = np.atleast_1d(np.asarray(tt.delta_tdb_tt, dtype=np.float64))
        tdb = tt.tdb

        # TT seconds since the (TT equivalent of the) TDB reference epoch
        jd1 = np.asarray(tt._time.jd1, dtype=np.float64)
        jd2 = np.asarray(tt._time.jd2, dtype=np.float64)
        dt = ((jd1 - self._epoch_tt_jd1) + (jd2 - self._epoch_tt_jd2)) * SEC_PER_DAY
        base = dt + dtdb - self._epoch_dtdb

        earth_pv = get_body_barycentric_posvel("earth", tdb)
        earth_pos = np.asarray(earth_pv[0].xyz.to(u.m).value, dtype=np.float64).T
        earth_vel = np.asarray(earth_pv[1].xyz.to(u.m / u.s).value, dtype=np.float64).T
        sun_pos = np.asarray(
            get_body_barycentric_posvel("sun", tdb)[0].xyz.to(u.m).value,
            dtype=np.float64).T

        sc_pos = np.stack([s(m) for s in self.splines], axis=1)
        obs_pos = earth_pos + sc_pos

        # relativistic (spacecraft position dot Earth velocity) term
        rel = np.einsum("ij,ij->i", sc_pos, earth_vel) / (C_LIGHT * C_LIGHT)
        # geometric light travel time (Roemer delay)
        geom = -np.einsum("ij,j->i", obs_pos, self.nhat) / C_LIGHT
        # solar Shapiro delay
        sun_rel = sun_pos - obs_pos
        r = np.sqrt(np.einsum("ij,ij->i", sun_rel, sun_rel))
        rcos = sun_rel.dot(self.nhat)
        shapiro = -2.0 * T_SUN * np.log(np.maximum(r - rcos, 1e-30) / AU)

        return base + rel - geom - shapiro


def merge_intervals(intervals):
    """Union of half-open intervals, returned sorted."""
    if len(intervals) == 0:
        return np.empty((0, 2), dtype=np.float64)
    iv = np.asarray(intervals, dtype=np.float64)
    iv = iv[np.argsort(iv[:, 0], kind="stable")]
    out = [iv[0].copy()]
    for start, stop in iv[1:]:
        if start <= out[-1][1]:
            if stop > out[-1][1]:
                out[-1][1] = stop
        else:
            out.append(np.array([start, stop], dtype=np.float64))
    return np.array(out, dtype=np.float64)


def union_times(times, intervals):
    """Boolean mask of times lying in the union of half-open intervals."""
    if len(intervals) == 0:
        return np.zeros(times.shape, dtype=bool)
    starts = intervals[:, 0]
    stops = intervals[:, 1]
    idx = np.searchsorted(starts, times, side="right") - 1
    ok = idx >= 0
    idx_c = np.clip(idx, 0, len(starts) - 1)
    ok &= times < stops[idx_c]
    return ok


def z2_two_harmonic(times, freqs, t0=None, batch=48, chunk=20000):
    """Z^2_2 (two harmonics) on a frequency grid.

    ``phi = 2*pi*f*t`` with a common offset removed from ``t`` (the offset only
    changes the phases of the complex sums, never the powers).
    """
    t = np.asarray(times, dtype=np.float64)
    if t0 is None:
        t0 = t[0] if t.size else 0.0
    t = t - t0
    n = t.size
    freqs = np.asarray(freqs, dtype=np.float64)
    power = np.zeros(len(freqs), dtype=np.float64)
    if n == 0:
        return power
    two_pi_t = 2.0 * np.pi * t
    for i in range(0, len(freqs), batch):
        f = freqs[i:i + batch]
        s1 = np.zeros(f.size, dtype=np.complex128)
        s2 = np.zeros(f.size, dtype=np.complex128)
        for j in range(0, n, chunk):
            phase = np.outer(f, two_pi_t[j:j + chunk])
            c = np.cos(phase) + 1j * np.sin(phase)
            s1 += c.sum(axis=1)
            s2 += (c * c).sum(axis=1)
        power[i:i + f.size] = 2.0 / n * (np.abs(s1) ** 2 + np.abs(s2) ** 2)
    return power


def _add_phase_arc(exposure, a, b, nbin, bin_width):
    """Add an arc [a, b] (phases in [0, 1], a < b) to the exposure bins."""
    lo_bin = int(np.floor(a * nbin))
    hi_bin = int(np.floor(b * nbin))
    if hi_bin >= nbin:            # b == 1.0 exactly (wrap boundary)
        hi_bin = nbin - 1
    if lo_bin == hi_bin:
        exposure[lo_bin] += b - a
        return
    exposure[lo_bin] += (lo_bin + 1) * bin_width - a
    if hi_bin > lo_bin + 1:
        exposure[lo_bin + 1:hi_bin] += bin_width
    exposure[hi_bin] += b - hi_bin * bin_width


def phase_exposure(bary_gti, freq, nbin):
    """Exposure (barycentric seconds) per phase bin from the union of GTIs.

    Phase is ``(freq * t) mod 1``; between two barycentric times the phase is
    linear, so the time each GTI spends inside every bin is integrated
    analytically (partial cycles and phase wraps are handled exactly).
    """
    bin_width = 1.0 / nbin
    exposure = np.zeros(nbin, dtype=np.float64)
    if freq == 0.0 or len(bary_gti) == 0:
        return exposure
    for start, stop in np.asarray(bary_gti, dtype=np.float64):
        if not stop > start:
            continue
        # number of cycles covered, and the phase advance of the partial cycle
        span = freq * (stop - start)
        n_full = int(np.floor(span))
        frac = span - n_full
        if n_full > 0:                       # whole cycles hit every bin equally
            exposure += n_full * bin_width
        if frac <= 0.0:
            continue
        p0 = float(np.mod(freq * start, 1.0))
        end = p0 + frac
        if end <= 1.0:
            _add_phase_arc(exposure, p0, end, nbin, bin_width)
        else:                                # wraps past phase 1 -> 0
            _add_phase_arc(exposure, p0, 1.0, nbin, bin_width)
            _add_phase_arc(exposure, 0.0, end - 1.0, nbin, bin_width)
    return exposure / freq


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------
def run(data_dir, config_path, out_path):
    with open(config_path) as fh:
        cfg = json.load(fh)

    win_lo, win_hi = (float(v) for v in cfg["tt_window"])
    pi_lo, pi_hi = (float(v) for v in cfg["pi_range"])
    epoch_mjd = float(cfg["epoch_tdb_mjd"])
    grid = cfg["frequency_grid"]
    nbin = int(cfg["phase_bins"])
    band_edges = np.asarray(cfg["band_edges_pi"], dtype=np.float64)

    event_file, orbit_file, kernel_file = find_data_files(data_dir)
    if event_file is None or orbit_file is None:
        raise RuntimeError("could not locate EVENTS/ORBIT FITS files in %s" % data_dir)

    # ---- events & GTIs ---------------------------------------------------
    with fits.open(event_file, memmap=False) as hdul:
        ev_hdu = None
        gti_hdu = None
        for h in hdul:
            nm = h.name.upper()
            if nm == "EVENTS":
                ev_hdu = h
            elif nm == "GTI":
                gti_hdu = h
        if ev_hdu is None:
            ev_hdu = hdul[1]
        if gti_hdu is None:
            gti_hdu = hdul[2]
        ev_hdr = ev_hdu.header.copy()
        ev_tzero = float(ev_hdr.get("TIMEZERO", 0.0) or 0.0)
        times = np.asarray(ev_hdu.data["TIME"], dtype=np.float64) + ev_tzero
        pi = np.asarray(ev_hdu.data["PI"], dtype=np.float64)
        tz_hdr = gti_hdu.header
        gzero = float(tz_hdr.get("TIMEZERO", ev_tzero) or 0.0)
        g_start = np.asarray(gti_hdu.data["START"], dtype=np.float64) + gzero
        g_stop = np.asarray(gti_hdu.data["STOP"], dtype=np.float64) + gzero

    def try_get(keys, default):
        for src in (tz_hdr, ev_hdr):
            for key in keys:
                if key in src and src[key] is not None:
                    try:
                        return float(src[key])
                    except (TypeError, ValueError):
                        pass
        return default

    mjdrefi = try_get(("MJDREFI",), DEFAULT_MJDREFI)
    mjdreff = try_get(("MJDREFF",), DEFAULT_MJDREFF)
    ra = try_get(("RA_OBJ", "RA_NOM"), DEFAULT_RA)
    dec = try_get(("DEC_OBJ", "DEC_NOM"), DEFAULT_DEC)

    # clip GTIs against the window (half-open everywhere)
    lo = np.maximum(g_start, win_lo)
    hi = np.minimum(g_stop, win_hi)
    keep = hi > lo
    tt_gti = np.stack([lo[keep], hi[keep]], axis=1).astype(np.float64)
    order = np.argsort(tt_gti[:, 0], kind="stable")
    tt_gti = tt_gti[order]

    # ---- selection -------------------------------------------------------
    gti_union = merge_intervals(tt_gti)
    sel = (times >= win_lo) & (times < win_hi)
    sel &= (pi >= pi_lo) & (pi < pi_hi)
    sel &= union_times(times, gti_union)
    rows = np.nonzero(sel)[0].astype(np.int64)
    sel_times = times[rows]
    sel_pi = pi[rows]

    # ---- barycentring ----------------------------------------------------
    bary = Barycenter(orbit_file, kernel_file, ra, dec, mjdrefi, mjdreff, epoch_mjd)
    bary_time = bary.barycentric_seconds(sel_times)
    bary_gti = np.empty_like(tt_gti)
    if len(tt_gti):
        flat = bary.barycentric_seconds(tt_gti.reshape(-1))
        bary_gti = flat.reshape(-1, 2).astype(np.float64)

    # ---- frequency search ------------------------------------------------
    a, d, n = float(grid[0]), float(grid[1]), int(grid[2])
    freqs = a + d * np.arange(n, dtype=np.float64)
    if len(bary_time) > 0:
        power = z2_two_harmonic(bary_time, freqs)
    else:
        power = np.zeros(n, dtype=np.float64)
    best_index = int(np.argmax(power)) if n > 0 else 0
    best_freq = float(freqs[best_index]) if n > 0 else a

    # ---- folding ---------------------------------------------------------
    nbands = len(band_edges) - 1
    counts = np.zeros((max(nbands, 0), nbin), dtype=np.int64)
    if len(bary_time) > 0:
        phase = np.mod(best_freq * bary_time, 1.0)
        bins = np.floor(phase * nbin).astype(np.int64)
        np.clip(bins, 0, nbin - 1, out=bins)
        for b in range(nbands):
            in_band = (sel_pi >= band_edges[b]) & (sel_pi < band_edges[b + 1])
            if np.any(in_band):
                counts[b] = np.bincount(bins[in_band], minlength=nbin)[:nbin]

    exposure = phase_exposure(merge_intervals(bary_gti), best_freq, nbin) if len(bary_gti) else np.zeros(nbin)

    # ---- write -----------------------------------------------------------
    np.savez(
        out_path,
        rows=rows.astype(np.int64),
        tt_gti=np.asarray(tt_gti, dtype=np.float64).reshape(-1, 2),
        bary_time=np.asarray(bary_time, dtype=np.float64),
        bary_gti=np.asarray(bary_gti, dtype=np.float64).reshape(-1, 2),
        power=np.asarray(power, dtype=np.float64),
        best_index=np.array(best_index, dtype=np.int64),
        counts=np.asarray(counts, dtype=np.int64),
        exposure=np.asarray(exposure, dtype=np.float64),
    )
    return out_path


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", required=True, help="directory with FITS data")
    ap.add_argument("--config", required=True, help="observation JSON config")
    ap.add_argument("--out", required=True, help="output NPZ file")
    args = ap.parse_args()
    run(args.data, args.config, args.out)


if __name__ == "__main__":
    main()
