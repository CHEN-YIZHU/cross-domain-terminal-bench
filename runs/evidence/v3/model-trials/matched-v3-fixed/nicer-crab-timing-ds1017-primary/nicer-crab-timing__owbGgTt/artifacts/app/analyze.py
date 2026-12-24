#!/usr/bin/env python
"""Recover and measure the Crab pulse in a NICER observation.

Offline, response-free counting analysis of a NICER event list:

  * select events by native-TT window and PI band (half-open intervals),
  * clip the archive GTIs against the window,
  * barycentre event times and GTI endpoints with the local DE421 kernel and
    the tabulated NICER orbit (geometric light travel time, the spacecraft
    position / Earth velocity relativistic term, solar Shapiro delay),
  * run a two-harmonic Z^2_2 search over the requested frequency grid,
  * fold the events and integrate the barycentric exposure per phase bin.

Usage:
    python analyze.py --data DIR --config CONFIG.json --out OUT.npz
"""

import argparse
import glob
import json
import os
import warnings

import numpy as np

SEC_PER_DAY = 86400.0
MJD_OFFSET = 2400000.5


# ----------------------------------------------------------------------------
# input discovery / loading
# ----------------------------------------------------------------------------
def find_inputs(datadir):
    """Locate the event list, the orbit file and a JPL kernel in *datadir*."""
    from astropy.io import fits

    events = orbit = None
    candidates = sorted(
        glob.glob(os.path.join(datadir, "*.fits*"))
        + glob.glob(os.path.join(datadir, "*.evt*"))
        + glob.glob(os.path.join(datadir, "*.gti*"))
    )
    for fname in candidates:
        try:
            with fits.open(fname, memmap=True) as hdul:
                names = [h.name.upper() for h in hdul]
        except Exception:
            continue
        if events is None and "EVENTS" in names:
            events = fname
        if orbit is None and "ORBIT" in names:
            orbit = fname

    kernel = None
    for k in sorted(glob.glob(os.path.join(datadir, "*.bsp"))):
        if "de4" in os.path.basename(k).lower():
            kernel = k
            break
    if kernel is None:
        kernels = sorted(glob.glob(os.path.join(datadir, "*.bsp")))
        if kernels:
            kernel = kernels[0]
    return events, orbit, kernel


def _num(value):
    """Header value -> float, tolerating Fortran-style exponents in strings."""
    if isinstance(value, (bytes, str)):
        txt = value.decode() if isinstance(value, bytes) else value
        return float(txt.replace("D", "E").replace("d", "e").strip())
    return float(value)


def _timezero(hdr):
    if "TIMEZERO" in hdr:
        return _num(hdr["TIMEZERO"])
    if "TIMEZERI" in hdr:
        return _num(hdr["TIMEZERI"]) + _num(hdr.get("TIMEZERF", 0.0))
    return 0.0


def _mjdref(hdr, default=0.0):
    if "MJDREF" in hdr:
        return _num(hdr["MJDREF"])
    if "MJDREFI" in hdr:
        return _num(hdr["MJDREFI"]) + _num(hdr.get("MJDREFF", 0.0))
    return default


def read_events(path):
    """Return (mission TT seconds, PI channels, MJDREF) from the EVENTS HDU."""
    from astropy.io import fits

    with fits.open(path, memmap=True) as hdul:
        hdr = hdul["EVENTS"].header
        data = hdul["EVENTS"].data
        tz = _timezero(hdr)
        times = np.asarray(data["TIME"], dtype=np.float64) + tz
        pi = np.asarray(data["PI"], dtype=np.int64)
        mjdref = _mjdref(hdr)
    return times, pi, mjdref


def read_gti(path):
    """Return (start, stop, MJDREF) from the GTI HDU in native TT seconds."""
    from astropy.io import fits

    with fits.open(path, memmap=True) as hdul:
        hdr = hdul["GTI"].header
        data = hdul["GTI"].data
        tz = _timezero(hdr)
        start = np.asarray(data["START"], dtype=np.float64) + tz
        stop = np.asarray(data["STOP"], dtype=np.float64) + tz
        mjdref = _mjdref(hdr)
    return start, stop, mjdref


def read_source_coords(ev_path, orb_path):
    """ICRS source coordinates from the FITS headers."""
    from astropy.io import fits

    ra = dec = None
    with fits.open(ev_path, memmap=True) as hdul:
        for hdu in hdul:
            hdr = hdu.header
            if ra is None and "RA_OBJ" in hdr:
                ra = hdr["RA_OBJ"]
            if dec is None and "DEC_OBJ" in hdr:
                dec = hdr["DEC_OBJ"]
            if ra is not None and dec is not None:
                break
    if ra is None or dec is None:
        with fits.open(orb_path, memmap=True) as hdul:
            hdr = hdul["ORBIT"].header
            ra = hdr["RA_OBJ"] if ra is None else ra
            dec = hdr["DEC_OBJ"] if dec is None else dec
    return float(ra), float(dec)


def read_orbit(path, mjdref_fallback):
    """Return (mission TT seconds, X, Y, Z in metres, MJDREF) of the orbit."""
    from astropy.io import fits

    with fits.open(path, memmap=True) as hdul:
        hdu = hdul["ORBIT"]
        hdr = hdu.header
        data = hdu.data
        tz = _timezero(hdr)
        t = np.asarray(data["TIME"], dtype=np.float64) + tz
        x = np.asarray(data["X"], dtype=np.float64)
        y = np.asarray(data["Y"], dtype=np.float64)
        z = np.asarray(data["Z"], dtype=np.float64)
        if "QUALITY" in data.names:
            good = np.asarray(data["QUALITY"]) == 0
            if 3 < good.sum() < good.size:
                t, x, y, z = t[good], x[good], y[good], z[good]
        mjdref = _mjdref(hdr, mjdref_fallback)
    order = np.argsort(t, kind="stable")
    return t[order], x[order], y[order], z[order], mjdref


# ----------------------------------------------------------------------------
# orbit interpolation (cubic, segment by segment)
# ----------------------------------------------------------------------------
class OrbitInterpolator:
    """Cubic-spline interpolation of the spacecraft position in mission time.

    The orbit table has a long gap with no data; each contiguous segment is
    interpolated separately so no spline is ever drawn across the gap.
    """

    def __init__(self, t, x, y, z):
        self.t = np.asarray(t, dtype=np.float64)
        self.t0 = self.t[0]
        self.xyz = np.vstack([np.asarray(x, np.float64),
                              np.asarray(y, np.float64),
                              np.asarray(z, np.float64)])
        dt = np.diff(self.t)
        med = np.median(dt) if dt.size else 1.0
        gaps = np.where(dt > 10.0 * med)[0]
        bounds = [0] + [int(g) + 1 for g in gaps] + [len(self.t)]
        self.segments = []
        for a, b in zip(bounds[:-1], bounds[1:]):
            if b - a < 2:
                continue
            xs = self.t[a:b] - self.t0
            self.segments.append((self.t[a], self.t[b - 1],
                                  [_make_spline(xs, self.xyz[i, a:b])
                                   for i in range(3)]))
        self._global = [_make_spline(self.t - self.t0, self.xyz[i])
                        for i in range(3)]

    def __call__(self, t):
        t = np.asarray(t, dtype=np.float64)
        shape = t.shape
        flat = t.ravel()
        out = np.empty((3, flat.size), dtype=np.float64)
        done = np.zeros(flat.size, dtype=bool)
        for t_lo, t_hi, spl in self.segments:
            m = (~done) & (flat >= t_lo) & (flat <= t_hi)
            if not np.any(m):
                continue
            xs = flat[m] - self.t0
            for i in range(3):
                out[i, m] = spl[i](xs)
            done |= m
        if not done.all():
            m = ~done
            xs = flat[m] - self.t0
            for i in range(3):
                out[i, m] = self._global[i](xs)
        return out.reshape((3,) + shape)


def _make_spline(x, y):
    from scipy.interpolate import InterpolatedUnivariateSpline

    if len(x) >= 4:
        return InterpolatedUnivariateSpline(x, y, k=3, ext="extrapolate")
    if len(x) >= 2:
        return InterpolatedUnivariateSpline(x, y, k=len(x) - 1, ext="extrapolate")
    return lambda xx, _v=y[0]: np.full(np.shape(xx), _v, dtype=np.float64)


# ----------------------------------------------------------------------------
# barycentric correction
# ----------------------------------------------------------------------------
class Barycenter:
    """Mission-time TT -> barycentric TDB seconds relative to an epoch."""

    def __init__(self, mjdref, orbit, ra_deg, dec_deg, epoch_mjd):
        import astropy.constants as const
        import astropy.units as u
        from astropy.coordinates import SkyCoord
        from astropy.time import Time

        self.mjdref = float(mjdref)
        self.orbit = orbit
        self.mjd_whole = float(np.floor(self.mjdref))
        self.mjd_frac = self.mjdref - self.mjd_whole
        self.jd1_base = self.mjd_whole + MJD_OFFSET
        self.nvec = np.array(
            SkyCoord(ra_deg * u.deg, dec_deg * u.deg, frame="icrs")
            .cartesian.xyz.value, dtype=np.float64)
        self.nvec /= np.linalg.norm(self.nvec)
        self.tsun = (const.G * const.M_sun / const.c ** 3).to_value(u.s)
        self.epoch_whole = float(np.floor(epoch_mjd))
        self.epoch_frac = epoch_mjd - self.epoch_whole
        self.epoch = Time(self.epoch_whole + MJD_OFFSET, self.epoch_frac,
                          format="jd", scale="tdb")

    # -- helpers ----------------------------------------------------------
    def _to_time(self, tt_seconds, scale):
        """Split mission seconds into an accurate (jd1, jd2) pair."""
        tt = np.asarray(tt_seconds, dtype=np.float64)
        days = np.floor(tt / SEC_PER_DAY)
        sec_in_day = tt - days * SEC_PER_DAY
        frac = self.mjd_frac + sec_in_day / SEC_PER_DAY
        carry = np.floor(frac)
        jd1 = self.jd1_base + days + carry
        jd2 = frac - carry
        return jd1, jd2, scale

    def _from_time(self, time):
        """Mission TT seconds from an astropy Time object."""
        jd1, jd2 = time.jd1, time.jd2
        return ((jd1 - self.jd1_base) + (jd2 - self.mjd_frac)) * SEC_PER_DAY

    def _satellite_pos(self, time):
        import astropy.units as u

        return self.orbit(self._from_time(time)) * u.m

    # -- public API -------------------------------------------------------
    def __call__(self, tt_seconds, chunk=60000):
        import astropy.constants as const
        import astropy.units as u
        from astropy.coordinates import get_body_barycentric_posvel
        from astropy.time import Time, TimeDelta

        tt_np = np.atleast_1d(np.asarray(tt_seconds, dtype=np.float64))
        out = np.empty(tt_np.size, dtype=np.float64)
        for lo in range(0, tt_np.size, chunk):
            sl = slice(lo, min(lo + chunk, tt_np.size))
            jd1, jd2, _ = self._to_time(tt_np[sl], "tt")
            t = Time(jd1, jd2, format="jd", scale="tt")
            tdb_geo = t.tdb

            # spacecraft-position / Earth-velocity relativistic term
            earth_pos, earth_vel = get_body_barycentric_posvel("earth", t)
            sat_pos = self._satellite_pos(t)
            corr = (sat_pos * earth_vel.xyz).sum(axis=0) / const.c ** 2
            tdb = tdb_geo + TimeDelta(corr.to_value(u.s), format="sec",
                                      scale="tdb")

            # geometric light travel time (Earth + spacecraft offset)
            earth_pos, _ = get_body_barycentric_posvel("earth", tdb)
            sat_pos = self._satellite_pos(tdb)
            obs_pos = earth_pos.xyz + sat_pos
            geom = (obs_pos * self.nvec[:, None]).sum(axis=0) / const.c

            # solar Shapiro delay (Sun only)
            sun_pos, _ = get_body_barycentric_posvel("sun", tdb)
            obs_sun = sun_pos.xyz - obs_pos
            r = np.sqrt((obs_sun ** 2).sum(axis=0))
            rcosth = (obs_sun * self.nvec[:, None]).sum(axis=0)
            shapiro = (-2.0 * self.tsun
                       * np.log((r - rcosth).to_value(u.m) / const.au.to_value(u.m)))

            out[sl] = ((tdb - self.epoch).to_value(u.s)
                       + geom.to_value(u.s) - shapiro)
        return out


# ----------------------------------------------------------------------------
# timing search and folding
# ----------------------------------------------------------------------------
def zmachine(t, freqs, chunk=16):
    """Two-harmonic Z^2_2 statistic, Z2 = 2/N (|sum e^{i phi}|^2 + |sum e^{2i phi}|^2)."""
    n = t.size
    power = np.empty(freqs.size, dtype=np.float64)
    if n == 0:
        power[:] = 0.0
        return power
    for lo in range(0, freqs.size, chunk):
        f = freqs[lo:lo + chunk]
        ph = 2.0 * np.pi * np.outer(f, t)
        c1 = np.exp(1j * ph).sum(axis=1)
        c2 = np.exp(2j * ph).sum(axis=1)
        power[lo:lo + chunk] = 2.0 / n * (np.abs(c1) ** 2 + np.abs(c2) ** 2)
    return power


def merge_intervals(intervals):
    """Sort intervals and merge any that touch or overlap (the GTI union)."""
    arr = np.asarray(intervals, dtype=np.float64).reshape(-1, 2)
    if arr.size == 0:
        return arr
    arr = arr[np.lexsort((arr[:, 1], arr[:, 0]))]
    out = []
    cur_lo, cur_hi = arr[0]
    for lo, hi in arr[1:]:
        if lo <= cur_hi:
            if hi > cur_hi:
                cur_hi = hi
        else:
            out.append((cur_lo, cur_hi))
            cur_lo, cur_hi = lo, hi
    out.append((cur_lo, cur_hi))
    return np.asarray(out, dtype=np.float64)


def phase_exposure(bary_gti, freq, nbins):
    """Exposure per phase bin (barycentric seconds) inside the GTI union.

    Phase is linear in barycentric time (phi = freq*t), so the time spent in
    each phase bin is computed analytically, including partial cycles and
    wraps across phase zero.
    """
    exposure = np.zeros(nbins, dtype=np.float64)
    if nbins <= 0 or not np.isfinite(freq) or freq <= 0:
        return exposure
    edges = np.arange(nbins + 1, dtype=np.float64) / nbins
    lo_edge = edges[:-1]
    hi_edge = edges[1:]
    span = merge_intervals(bary_gti)
    for t0, t1 in span:
        if not (np.isfinite(t0) and np.isfinite(t1)) or t1 <= t0:
            continue
        start = freq * t0
        length = freq * (t1 - t0)
        nfull = np.floor(length)
        rem = length - nfull
        acc = np.full(nbins, nfull / nbins, dtype=np.float64)
        if rem > 0:
            phi0 = start - np.floor(start)
            phi1 = phi0 + rem
            if phi1 <= 1.0:
                acc += np.clip(np.minimum(phi1, hi_edge) - np.maximum(phi0, lo_edge),
                               0.0, None)
            else:
                acc += np.clip(np.minimum(1.0, hi_edge) - np.maximum(phi0, lo_edge),
                               0.0, None)
                tail = phi1 - 1.0
                acc += np.clip(np.minimum(tail, hi_edge) - lo_edge, 0.0, None)
        exposure += acc / freq
    return exposure


# ----------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------
def main(argv=None):
    ap = argparse.ArgumentParser(description="Crab pulse timing analysis")
    ap.add_argument("--data", required=True, help="directory with FITS data")
    ap.add_argument("--config", required=True, help="JSON configuration")
    ap.add_argument("--out", required=True, help="output NPZ file")
    args = ap.parse_args(argv)

    warnings.filterwarnings("ignore")
    with open(args.config) as fh:
        cfg = json.load(fh)

    tt_window = np.asarray(cfg["tt_window"], dtype=np.float64)
    pi_lo, pi_hi = float(cfg["pi_range"][0]), float(cfg["pi_range"][1])
    epoch_mjd = float(cfg["epoch_tdb_mjd"])
    f0, df, nf = cfg["frequency_grid"]
    f0, df, nf = float(f0), float(df), int(round(float(nf)))
    nbins = int(cfg["phase_bins"])
    band_edges = np.asarray(cfg["band_edges_pi"], dtype=np.float64)

    ev_path, orb_path, kernel = find_inputs(args.data)
    if ev_path is None or orb_path is None:
        raise SystemExit("could not locate EVENTS/ORBIT FITS data in %s" % args.data)

    # ---- selection (half-open intervals) --------------------------------
    times, pi, mjdref = read_events(ev_path)
    gstart, gstop, gmjdref = read_gti(ev_path)
    if not mjdref:
        mjdref = gmjdref

    sel = ((times >= tt_window[0]) & (times < tt_window[1])
           & (pi >= pi_lo) & (pi < pi_hi))
    rows = np.nonzero(sel)[0]
    ev_t = times[rows]
    ev_pi = pi[rows]

    cs = np.maximum(gstart, tt_window[0])
    ce = np.minimum(gstop, tt_window[1])
    keep = ce > cs
    tt_gti = np.column_stack([cs[keep], ce[keep]])
    if tt_gti.size:
        order = np.lexsort((tt_gti[:, 1], tt_gti[:, 0]))
        tt_gti = tt_gti[order]

    # ---- barycentric correction ----------------------------------------
    import astropy.coordinates as coordinates

    if kernel:
        coordinates.solar_system_ephemeris.set(kernel)
    else:
        try:
            coordinates.solar_system_ephemeris.set("de421")
        except Exception:
            coordinates.solar_system_ephemeris.set("builtin")

    ra, dec = read_source_coords(ev_path, orb_path)
    ot, ox, oy, oz, _omjdref = read_orbit(orb_path, mjdref)
    orbit = OrbitInterpolator(ot, ox, oy, oz)
    bary = Barycenter(mjdref, orbit, ra, dec, epoch_mjd)

    n_ev = ev_t.size
    n_g = tt_gti.shape[0]
    both = np.concatenate([ev_t, tt_gti.reshape(-1)])
    bary_all = bary(both) if both.size else np.zeros(0)
    bary_time = np.ascontiguousarray(bary_all[:n_ev], dtype=np.float64)
    bary_gti = np.ascontiguousarray(bary_all[n_ev:], dtype=np.float64).reshape(n_g, 2)

    # ---- timing search --------------------------------------------------
    t = bary_time - bary_time[0] if n_ev else bary_time
    freqs = float(f0) + np.arange(nf, dtype=np.float64) * float(df)
    power = zmachine(t, freqs)
    best_index = int(np.argmax(power)) if power.size else 0

    # ---- folding --------------------------------------------------------
    best_f = float(freqs[best_index]) if power.size else float(f0)
    phase = np.mod(best_f * bary_time, 1.0)
    bins = np.minimum((phase * nbins).astype(np.int64), nbins - 1)
    nband = max(band_edges.size - 1, 0)
    counts = np.zeros((nband, nbins), dtype=np.int64)
    for i in range(nband):
        m = (ev_pi >= band_edges[i]) & (ev_pi < band_edges[i + 1])
        if np.any(m):
            counts[i] = np.bincount(bins[m], minlength=nbins)[:nbins]

    exposure = phase_exposure(bary_gti, best_f, nbins)

    # ---- output (no object arrays) --------------------------------------
    d = os.path.dirname(os.path.abspath(args.out))
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    np.savez(
        args.out,
        rows=np.asarray(rows, dtype=np.int64),
        tt_gti=np.ascontiguousarray(tt_gti, dtype=np.float64),
        bary_time=np.ascontiguousarray(bary_time, dtype=np.float64),
        bary_gti=np.ascontiguousarray(bary_gti, dtype=np.float64),
        power=np.asarray(power, dtype=np.float64),
        best_index=np.asarray(best_index, dtype=np.int64),
        counts=np.asarray(counts, dtype=np.int64),
        exposure=np.asarray(exposure, dtype=np.float64),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
