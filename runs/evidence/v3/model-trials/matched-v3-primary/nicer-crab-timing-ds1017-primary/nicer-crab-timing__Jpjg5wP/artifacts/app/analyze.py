#!/usr/bin/env python
"""Reusable offline timing reduction of a NICER event list.

Given an energy selection (PI range) and an observing window, this script

  * selects photons from the ``EVENTS`` extension and clips the ``GTI``
    extension against the window (TT, mission seconds),
  * maps the selected event times and both endpoints of every clipped GTI
    to the Solar System barycentre (DE421, spacecraft orbit, geometric +
    relativistic + solar Shapiro terms), reporting TDB seconds relative to
    a reference epoch,
  * searches a uniform frequency grid with the two-harmonic Z^2_2 statistic,
  * folds the data at the best grid frequency and reports phase-resolved
    counts per PI band together with the barycentric exposure per phase
    bin (integrated over the union of the mapped GTIs).
"""

import argparse
import glob
import json
import os

import numpy as np
from astropy.io import fits
from astropy.time import Time
import astropy.constants as const
import astropy.units as u
from astropy.coordinates import (
    solar_system_ephemeris,
    get_body_barycentric_posvel,
)
from scipy.interpolate import CubicSpline

C_LIGHT = const.c.to_value(u.m / u.s)
AU_M = const.au.to_value(u.m)
GM_SUN = const.GM_sun.to_value(u.m**3 / u.s**2)
TSUN = GM_SUN / C_LIGHT**3  # GM_sun / c^3, seconds
SEC_PER_DAY = 86400.0


# --------------------------------------------------------------------------
# FITS handling
# --------------------------------------------------------------------------
def find_files(data_dir):
    """Locate the event list, the orbit file and the JPL kernel."""
    event_file = None
    orbit_file = None
    kernel_file = None
    for path in sorted(glob.glob(os.path.join(data_dir, '*'))):
        if not os.path.isfile(path):
            continue
        low = path.lower()
        if low.endswith('.bsp'):
            if kernel_file is None or 'de421' in low:
                kernel_file = path
            continue
        if not (low.endswith('.fits') or low.endswith('.fits.gz')
                or low.endswith('.fit') or low.endswith('.fit.gz')
                or low.endswith('.fts')):
            continue
        try:
            with fits.open(path, memmap=False) as hdul:
                names = [h.name.upper() for h in hdul]
        except Exception:
            continue
        if 'EVENTS' in names and event_file is None:
            event_file = path
        elif 'ORBIT' in names and orbit_file is None:
            orbit_file = path
    return event_file, orbit_file, kernel_file


def _timezero(hdr):
    return float(hdr.get('TIMEZERO', 0.0))


def _mjdref(hdr):
    return float(hdr.get('MJDREFI', 0.0)) + float(hdr.get('MJDREFF', 0.0))


# --------------------------------------------------------------------------
# Barycentric correction
# --------------------------------------------------------------------------
class Barycenter:
    """Map mission TT seconds to TDB seconds relative to a reference epoch."""

    def __init__(self, mjdref, ra_deg, dec_deg, orbit_time, orbit_xyz,
                 kernel, epoch_tdb_mjd):
        self.mjdref = float(mjdref)
        self.ra = np.deg2rad(float(ra_deg))
        self.dec = np.deg2rad(float(dec_deg))
        self.epoch_tdb_mjd = float(epoch_tdb_mjd)
        cosd = np.cos(self.dec)
        self.L = np.array([cosd * np.cos(self.ra),
                           cosd * np.sin(self.ra),
                           np.sin(self.dec)])
        self.kernel = kernel
        order = np.argsort(orbit_time)
        self.ot = np.asarray(orbit_time, dtype=np.float64)[order]
        xyz = np.asarray(orbit_xyz, dtype=np.float64)[order]
        # cubic interpolation in mission time
        self.spl = [CubicSpline(self.ot, xyz[:, i]) for i in range(3)]

    def _sat_pos(self, sec):
        return np.vstack([s(sec) for s in self.spl])

    def _tt_time(self, sec):
        """Two-part JD (TT) built from mission seconds and the TT epoch."""
        sec = np.asarray(sec, dtype=np.float64)
        days = self.mjdref + sec / SEC_PER_DAY
        d_int = np.floor(days)
        frac = days - d_int
        jd1 = d_int + 2400000.5
        jd2 = frac
        return Time(jd1, jd2, format='jd', scale='tt', precision=9)

    def to_tdb(self, sec):
        """Return TDB seconds relative to ``epoch_tdb_mjd``."""
        sec = np.atleast_1d(np.asarray(sec, dtype=np.float64))
        tt = self._tt_time(sec)
        with solar_system_ephemeris.set(self.kernel):
            tdb = tt.tdb
            epos, evel = get_body_barycentric_posvel('earth', tdb)
            sunpos, _ = get_body_barycentric_posvel('sun', tdb)
        epos = epos.xyz.to_value(u.m)
        evel = evel.xyz.to_value(u.m / u.s)
        sunpos = sunpos.xyz.to_value(u.m)

        satpos = self._sat_pos(sec)
        r_obs = epos + satpos  # SSB -> observatory

        # geometric light travel (Roemer + parallax, no proper motion)
        roemer = (self.L @ r_obs) / C_LIGHT

        # spacecraft position - Earth velocity relativistic term
        topo = np.sum(satpos * evel, axis=0) / C_LIGHT**2

        # solar Shapiro delay
        obs_sun = sunpos - r_obs
        rsun = np.sqrt(np.sum(obs_sun ** 2, axis=0))
        rcosth = self.L @ obs_sun
        shapiro = -2.0 * TSUN * np.log((rsun - rcosth) / AU_M)

        # TDB - epoch in seconds (two-part to preserve precision)
        ep = Time(self.epoch_tdb_mjd, format='mjd', scale='tdb', precision=9)
        dt = ((tdb.jd1 - ep.jd1) + (tdb.jd2 - ep.jd2)) * SEC_PER_DAY

        return dt + roemer + topo - shapiro


# --------------------------------------------------------------------------
# Selection helpers
# --------------------------------------------------------------------------
def clip_gtis(start, stop, window):
    """Clip GTIs to the half-open observing window; chronological order."""
    start = np.asarray(start, dtype=np.float64)
    stop = np.asarray(stop, dtype=np.float64)
    order = np.argsort(start, kind='stable')
    start = start[order]
    stop = stop[order]
    lo = np.maximum(start, float(window[0]))
    hi = np.minimum(stop, float(window[1]))
    keep = hi > lo
    return lo[keep], hi[keep]


def in_intervals(x, lo, hi):
    """Half-open membership test x in [lo, hi) for a sorted, disjoint set."""
    x = np.asarray(x, dtype=np.float64)
    out = np.zeros(x.shape, dtype=bool)
    if len(lo) == 0:
        return out
    idx = np.searchsorted(lo, x, side='right') - 1
    ok = idx >= 0
    out[ok] = x[ok] < hi[idx[ok]]
    return out


# --------------------------------------------------------------------------
# Timing search
# --------------------------------------------------------------------------
def z2_power(t, freqs):
    """Two-harmonic Z^2_2 statistic on a uniform frequency grid."""
    t = np.asarray(t, dtype=np.float64)
    freqs = np.asarray(freqs, dtype=np.float64)
    n_events = t.size
    power = np.zeros(freqs.size, dtype=np.float64)
    if n_events == 0 or freqs.size == 0:
        return power
    # Removing a common time offset improves the numerical behaviour.
    t0 = t.mean()
    dt = t - t0
    chunk = max(1, int(2_000_000 // max(1, n_events)))
    for start in range(0, freqs.size, chunk):
        f = freqs[start:start + chunk]
        phi = np.outer(f, dt) * (2.0 * np.pi)
        c1 = np.cos(phi)
        s1 = np.sin(phi)
        c2 = np.cos(2.0 * phi)
        s2 = np.sin(2.0 * phi)
        p1 = np.sum(c1, axis=1) ** 2 + np.sum(s1, axis=1) ** 2
        p2 = np.sum(c2, axis=1) ** 2 + np.sum(s2, axis=1) ** 2
        power[start:start + chunk] = 2.0 / n_events * (p1 + p2)
    return power


# --------------------------------------------------------------------------
# Exposure
# --------------------------------------------------------------------------
def merge_intervals(lo, hi):
    """Union of half-open intervals, returned as sorted disjoint (lo, hi)."""
    lo = np.asarray(lo, dtype=np.float64)
    hi = np.asarray(hi, dtype=np.float64)
    if lo.size == 0:
        return lo, hi
    order = np.argsort(lo, kind='stable')
    lo = lo[order]
    hi = hi[order]
    m_lo = lo[0]
    m_hi = hi[0]
    out_lo = []
    out_hi = []
    for a, b in zip(lo[1:], hi[1:]):
        if a <= m_hi:
            if b > m_hi:
                m_hi = b
        else:
            out_lo.append(m_lo)
            out_hi.append(m_hi)
            m_lo, m_hi = a, b
    out_lo.append(m_lo)
    out_hi.append(m_hi)
    return np.asarray(out_lo, dtype=np.float64), np.asarray(out_hi, dtype=np.float64)


def phase_exposure(bary_gti, freq, nbins):
    """Barycentric time spent in each phase bin over the union of GTIs.

    Phase is linear in barycentric seconds, ``phi = f * t`` with ``t`` the
    barycentric time relative to the reference epoch.  The phase interval
    covered by a GTI is split at every multiple of ``1 / nbins`` and each
    piece is assigned to the bin containing its midpoint.
    """
    exposure = np.zeros(nbins, dtype=np.float64)
    if freq <= 0.0 or len(bary_gti) == 0:
        return exposure
    intervals = np.asarray(bary_gti, dtype=np.float64)
    u_lo, u_hi = merge_intervals(intervals[:, 0], intervals[:, 1])
    for b0, b1 in zip(u_lo, u_hi):
        if b1 <= b0:
            continue
        q0 = freq * b0          # unwrapped phase at start
        q1 = freq * b1          # unwrapped phase at end
        length = q1 - q0
        if length <= 0.0:
            continue
        scale = float(nbins)
        j_lo = int(np.floor(q0 * scale)) + 1
        j_hi = int(np.ceil(q1 * scale)) - 1
        if j_hi >= j_lo:
            j = np.arange(j_lo, j_hi + 1, dtype=np.float64)
            inner = j / scale
        else:
            inner = np.empty(0, dtype=np.float64)
        edges = np.concatenate(([q0], inner, [q1]))
        edges.sort()
        dphi = np.diff(edges)
        if dphi.size == 0:
            continue
        good = dphi > 0.0
        dphi = dphi[good]
        if dphi.size == 0:
            continue
        mid = 0.5 * (edges[:-1] + edges[1:])[good]
        idx = np.floor((mid % 1.0) * scale).astype(np.int64)
        np.clip(idx, 0, nbins - 1, out=idx)
        exposure += np.bincount(idx, weights=dphi / freq, minlength=nbins)[:nbins]
    return exposure


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--data', required=True, help='directory with data files')
    ap.add_argument('--config', required=True, help='JSON configuration')
    ap.add_argument('--out', required=True, help='output NPZ file')
    args = ap.parse_args()

    with open(args.config) as fh:
        cfg = json.load(fh)

    tt_window = [float(cfg['tt_window'][0]), float(cfg['tt_window'][1])]
    pi_range = [float(cfg['pi_range'][0]), float(cfg['pi_range'][1])]
    epoch_tdb_mjd = float(cfg['epoch_tdb_mjd'])
    grid = cfg['frequency_grid']
    f_start, f_step, f_count = float(grid[0]), float(grid[1]), int(grid[2])
    nbins = int(cfg['phase_bins'])
    band_edges = np.asarray(cfg['band_edges_pi'], dtype=np.float64)

    event_file, orbit_file, kernel_file = find_files(args.data)
    if event_file is None:
        raise RuntimeError('no EVENTS extension found under %s' % args.data)
    if orbit_file is None:
        raise RuntimeError('no ORBIT extension found under %s' % args.data)
    if kernel_file is None:
        kernel_file = 'de421.bsp'

    # ---- events and GTIs ---------------------------------------------------
    with fits.open(event_file, memmap=False) as hdul:
        ev_hdu = hdul['EVENTS']
        gti_hdu = hdul['GTI']
        ev_hdr = ev_hdu.header
        ev_data = ev_hdu.data
        gti_hdr = gti_hdu.header
        gti_data = gti_hdu.data

        ra_deg = float(ev_hdr.get('RA_OBJ',
                                  ev_hdr.get('RA_NOM', 0.0)))
        dec_deg = float(ev_hdr.get('DEC_OBJ',
                                   ev_hdr.get('DEC_NOM', 0.0)))
        mjdref = _mjdref(ev_hdr)

        ev_time = np.asarray(ev_data['TIME'], dtype=np.float64) + _timezero(ev_hdr)
        ev_pi = np.asarray(ev_data['PI'], dtype=np.float64)
        gti_time = np.asarray(gti_data['START'], dtype=np.float64) + _timezero(gti_hdr)
        gti_stop = np.asarray(gti_data['STOP'], dtype=np.float64) + _timezero(gti_hdr)

    # ---- orbit -------------------------------------------------------------
    with fits.open(orbit_file, memmap=False) as hdul:
        orb_hdu = hdul['ORBIT']
        orb_hdr = orb_hdu.header
        otime = np.asarray(orb_hdu.data['TIME'], dtype=np.float64) \
            + _timezero(orb_hdr)
        oxyz = np.vstack([np.asarray(orb_hdu.data[k], dtype=np.float64)
                          for k in ('X', 'Y', 'Z')]).T

    # ---- selection ---------------------------------------------------------
    tt_lo, tt_hi = clip_gtis(gti_time, gti_stop, tt_window)
    pi_lo, pi_hi = pi_range[0], pi_range[1]

    mask = (ev_pi >= pi_lo) & (ev_pi < pi_hi)
    mask &= (ev_time >= tt_window[0]) & (ev_time < tt_window[1])
    mask &= in_intervals(ev_time, tt_lo, tt_hi)
    rows = np.nonzero(mask)[0].astype(np.int64)
    sel_time = ev_time[mask]
    sel_pi = ev_pi[mask]

    tt_gti = np.column_stack((tt_lo, tt_hi)).astype(np.float64)

    # ---- barycentric mapping ----------------------------------------------
    bary = Barycenter(mjdref, ra_deg, dec_deg, otime, oxyz,
                      kernel_file, epoch_tdb_mjd)
    bary_time = np.asarray(bary.to_tdb(sel_time), dtype=np.float64)
    gti_flat = tt_gti.reshape(-1)
    bary_flat = np.asarray(bary.to_tdb(gti_flat), dtype=np.float64)
    bary_gti = bary_flat.reshape(-1, 2).astype(np.float64)
    # keep endpoints ordered (mapping is monotonic to a fraction of a microsecond)
    lo_ok = bary_gti[:, 0] > bary_gti[:, 1]
    if np.any(lo_ok):
        bary_gti[lo_ok] = bary_gti[lo_ok][:, ::-1]

    # ---- frequency search --------------------------------------------------
    freqs = f_start + f_step * np.arange(f_count, dtype=np.float64)
    power = z2_power(bary_time, freqs)
    best_index = int(np.argmax(power))
    best_freq = float(freqs[best_index])

    # ---- folding -----------------------------------------------------------
    if bary_time.size:
        phase = np.mod(best_freq * bary_time, 1.0)
        bin_idx = np.floor(phase * nbins).astype(np.int64)
        np.clip(bin_idx, 0, nbins - 1, out=bin_idx)
    else:
        bin_idx = np.empty(0, dtype=np.int64)

    n_bands = band_edges.size - 1
    counts = np.zeros((n_bands, nbins), dtype=np.int64)
    flat_counts = counts.reshape(-1)
    for b in range(n_bands):
        emask = (sel_pi >= band_edges[b]) & (sel_pi < band_edges[b + 1])
        if not np.any(emask):
            continue
        flat = b * nbins + bin_idx[emask]
        flat_counts += np.bincount(flat, minlength=n_bands * nbins)[:n_bands * nbins]
    counts = flat_counts.reshape(n_bands, nbins)

    # ---- exposure ----------------------------------------------------------
    exposure = phase_exposure(bary_gti, best_freq, nbins)

    np.savez(
        args.out,
        rows=rows,
        tt_gti=tt_gti,
        bary_time=bary_time,
        bary_gti=bary_gti,
        power=power,
        best_index=np.int64(best_index),
        counts=counts,
        exposure=exposure,
    )
    print('selected %d events, %d GTIs, best f=%.9f Hz (index %d)'
          % (rows.size, tt_gti.shape[0], best_freq, best_index))
    print('exposure total %.6f s, GTI total %.6f s'
          % (exposure.sum(), np.sum(bary_gti[:, 1] - bary_gti[:, 0])))


if __name__ == '__main__':
    main()
