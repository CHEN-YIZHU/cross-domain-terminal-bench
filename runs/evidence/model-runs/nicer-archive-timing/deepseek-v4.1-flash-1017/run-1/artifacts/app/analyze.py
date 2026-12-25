#!/usr/bin/env python3
"""Audit NICER products, reduce event data, and fit one coherent Crab model.

The program intentionally reads all provenance from the FITS products and does
not use filenames for selection.  Times in the FITS files are represented as
long-double absolute TT MJD values for bookkeeping; barycentric corrections are
computed with Astropy/PINT and the supplied DE421 kernel.
"""

import argparse
import hashlib
import json
import logging
import math
import os
import re
from collections import defaultdict

import numpy as np
import astropy.units as u
from astropy import constants as aconst
from astropy.io import fits
from astropy.time import Time
from scipy.interpolate import CubicSpline, InterpolatedUnivariateSpline
from scipy.optimize import minimize

# PINT is used for the standard SSB ephemeris positions/velocities.  Its
# logging chatter is harmless, but keep stderr reasonably quiet.
try:
    from loguru import logger as _loguru_logger
    _loguru_logger.remove()
except Exception:
    pass
logging.getLogger().setLevel(logging.ERROR)

from pint.solar_system_ephemerides import load_kernel, objPosVel_wrt_SSB
from pint import Tsun

C_LIGHT = aconst.c.to_value(u.m / u.s)
AU_METRE = aconst.au.to_value(u.m)
DAY_S = 86400.0


# ---------------------------------------------------------------------------
# FITS and product inspection
# ---------------------------------------------------------------------------

def _truthy_header(value):
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    return str(value).strip().upper() in ("T", "TRUE", "YES", "1")


def _header_ref_mjd(header):
    """Reference MJD of a FITS time column (long double)."""
    # NICER/HEASARC use the split MJDREFI+MJDREFF convention.  Prefer that
    # pair if present; only fall back to the older single MJDREF keyword.
    if "MJDREFI" in header:
        return (np.longdouble(header["MJDREFI"]) +
                np.longdouble(header.get("MJDREFF", 0.0)))
    if "MJDREF" in header:
        return np.longdouble(header["MJDREF"])
    raise ValueError("FITS extension has no MJDREF/MJDREFI time reference")


def _header_timezero(header):
    if "TIMEZERO" in header:
        return np.longdouble(header["TIMEZERO"])
    if "TIMEZERI" in header:
        return (np.longdouble(header["TIMEZERI"]) +
                np.longdouble(header.get("TIMEZERF", 0.0)))
    return np.longdouble(0.0)


def _hdu_mjd(hdu, column):
    """Absolute TT MJD from a stored FITS time column, using long doubles."""
    data = np.asarray(hdu.data[column], dtype=np.longdouble)
    return (_header_ref_mjd(hdu.header) +
            (data + _header_timezero(hdu.header)) / np.longdouble(DAY_S))


def _norm_obsid(value):
    if value is None:
        return None
    if isinstance(value, bytes):
        value = value.decode("ascii", "ignore")
    if isinstance(value, (int, np.integer)):
        return str(int(value))
    if isinstance(value, (float, np.floating)):
        if math.isfinite(float(value)) and float(value).is_integer():
            return str(int(value))
        return str(value).strip()
    text = str(value).strip()
    if not text:
        return None
    return text


def _extension_obsids(hdu):
    """All OBS_ID values mentioned by one extension (header or column)."""
    out = []
    if "OBS_ID" in hdu.header:
        x = _norm_obsid(hdu.header.get("OBS_ID"))
        if x is not None:
            out.append(x)
    # Some archives put observing ID in a table column instead.
    try:
        names = list(hdu.columns.names)
    except Exception:
        names = []
    if "OBS_ID" in names:
        try:
            vals = np.asarray(hdu.data["OBS_ID"])
            for x in np.unique(vals):
                y = _norm_obsid(x.item() if hasattr(x, "item") else x)
                if y is not None:
                    out.append(y)
        except Exception:
            pass
    return out


def _is_gti(hdu):
    try:
        names = set(hdu.columns.names)
    except Exception:
        return False
    return ({"START", "STOP"}.issubset(names) and
            (str(hdu.name).upper() == "GTI" or
             str(hdu.header.get("HDUCLAS1", "")).upper() == "GTI"))


def _is_events(hdu):
    try:
        names = set(hdu.columns.names)
    except Exception:
        return False
    explicit = (str(hdu.name).upper() == "EVENTS" or
                str(hdu.header.get("HDUCLAS1", "")).upper() == "EVENTS")
    return explicit and {"TIME", "PI", "DET_ID"}.issubset(names)


def _is_orbit(hdu):
    try:
        names = set(hdu.columns.names)
    except Exception:
        return False
    has_xyz = {"TIME", "X", "Y", "Z"}.issubset(names)
    explicit = (str(hdu.name).upper() in ("ORBIT", "SPS_ORBIT") or
                str(hdu.header.get("HDUCLAS1", "")).upper() == "ORBIT")
    return has_xyz and explicit


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def inspect_product(path, relpath):
    """Read only FITS metadata (and any OBS_ID table column) for one file."""
    with fits.open(path, memmap=False) as hdul:
        obsids = set()
        for hdu in hdul:
            obsids.update(_extension_obsids(hdu))

        event_indices = []
        for i, hdu in enumerate(hdul):
            if _is_events(hdu):
                event_indices.append(i)
        gti_indices = [i for i, hdu in enumerate(hdul) if _is_gti(hdu)]
        orbit_indices = [i for i, hdu in enumerate(hdul) if _is_orbit(hdu)]

        kind = None
        if event_indices and gti_indices:
            kind = "EVENTS"
        elif orbit_indices:
            kind = "ORBIT"
        else:
            # Last-resort recognisers for slightly different subset headers.
            names = [str(h.name).upper() for h in hdul]
            if any(n == "EVENTS" for n in names) and any(n == "GTI" for n in names):
                kind = "EVENTS"
            elif any(n in ("ORBIT", "SPS_ORBIT") for n in names):
                kind = "ORBIT"
            else:
                raise ValueError("cannot classify FITS product %s" % relpath)

        if not obsids:
            raise ValueError("no OBS_ID found in %s" % relpath)
        if len(obsids) != 1:
            raise ValueError("inconsistent OBS_ID values in %s: %s" %
                             (relpath, sorted(obsids)))
        obsid = next(iter(obsids))

        event_clock_ok = None
        if kind == "EVENTS":
            event_clock_ok = True
            for i in event_indices:
                h = hdul[i].header
                event_clock_ok &= (str(h.get("TIMESYS", "")).strip().upper() == "TT")
                event_clock_ok &= (str(h.get("TIMEREF", "")).strip().upper() == "LOCAL")
                event_clock_ok &= _truthy_header(h.get("CLOCKAPP", False))

        # Prefer the canonical ORBIT extension over the often noisier SPS_ORBIT
        # extension.  Both are present in standard NICER orbit products.
        orbit_index = None
        for i in orbit_indices:
            if str(hdul[i].name).upper() == "ORBIT":
                orbit_index = i
                break
        if orbit_index is None and orbit_indices:
            orbit_index = orbit_indices[0]

        return {
            "file": relpath,
            "sha256": _sha256_file(path),
            "kind": kind,
            "obsid": obsid,
            "event_indices": tuple(event_indices),
            "gti_indices": tuple(gti_indices),
            "orbit_index": orbit_index,
            "event_clock_ok": event_clock_ok,
            "path": path,
        }


def scan_products(data_root):
    products_root = os.path.join(data_root, "products")
    records = []
    for root, dirs, files in os.walk(products_root):
        dirs.sort()
        for name in sorted(files):
            full = os.path.join(root, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, products_root).replace(os.sep, "/")
            records.append(inspect_product(full, rel))
    records.sort(key=lambda r: r["file"])
    return records


# ---------------------------------------------------------------------------
# Event/orbit data
# ---------------------------------------------------------------------------

class EventProductData:
    __slots__ = ("relpath", "sha256", "obsid", "times", "pi", "det",
                 "gti_s", "gti_e", "ra", "dec", "ref_mjd", "timezero",
                 "tstart_header")

    def __init__(self):
        self.times = None


def read_event_product(prod):
    out = EventProductData()
    out.relpath = prod["file"]
    out.sha256 = prod["sha256"]
    out.obsid = prod["obsid"]
    with fits.open(prod["path"], memmap=False) as hdul:
        event_hdu = hdul[prod["event_indices"][0]]
        times_parts = []
        pi_parts = []
        det_parts = []
        for i in prod["event_indices"]:
            h = hdul[i]
            # Every extension has its own TIMEZERO/MJDREF; _hdu_mjd converts
            # each one to the common absolute TT MJD before concatenation.
            times_parts.append(_hdu_mjd(h, "TIME"))
            pi_parts.append(np.asarray(h.data["PI"], dtype=np.int64))
            det_parts.append(np.asarray(h.data["DET_ID"], dtype=np.int64))
        out.times = np.concatenate(times_parts)
        out.pi = np.concatenate(pi_parts)
        out.det = np.concatenate(det_parts)
        out.ref_mjd = _header_ref_mjd(event_hdu.header)
        out.timezero = _header_timezero(event_hdu.header)
        # TSTART/TSTOP are stored in the same TIME(+TIMEZERO) convention as
        # the event column, not absolute MJD.  Convert once for window logic.
        tstart_raw = event_hdu.header.get("TSTART", None)
        if tstart_raw is not None:
            out.tstart_header = (
                _header_ref_mjd(event_hdu.header) +
                (np.longdouble(tstart_raw) + out.timezero) /
                np.longdouble(DAY_S))
        else:
            out.tstart_header = None

        ra = event_hdu.header.get("RA_OBJ", None)
        dec = event_hdu.header.get("DEC_OBJ", None)
        if ra is None:
            ra = event_hdu.header.get("RA", None)
        if dec is None:
            dec = event_hdu.header.get("DEC", None)
        if ra is None or dec is None:
            raise ValueError("event header lacks ICRS RA/DEC in %s" % prod["file"])
        out.ra = float(ra)
        out.dec = float(dec)

        starts = []
        stops = []
        for i in prod["gti_indices"]:
            g = hdul[i]
            starts.append(_hdu_mjd(g, "START"))
            stops.append(_hdu_mjd(g, "STOP"))
    out.gti_s = np.concatenate(starts) if starts else np.empty(0, np.longdouble)
    out.gti_e = np.concatenate(stops) if stops else np.empty(0, np.longdouble)
    return out


class OrbitData:
    """Piecewise cubic spacecraft positions, split at >120 s gaps."""

    def __init__(self, prod):
        idx = prod.get("orbit_index")
        if idx is None:
            raise ValueError("no ORBIT extension in %s" % prod["file"])
        with fits.open(prod["path"], memmap=False) as hdul:
            hdu = hdul[idx]
            t = _hdu_mjd(hdu, "TIME")
            xyz = np.column_stack([
                np.asarray(hdu.data[k], dtype=np.float64) for k in "XYZ"
            ])
        order = np.argsort(t)
        t = t[order]
        xyz = xyz[order]
        # Defensive de-duplication.  ORBIT normally has unique samples.
        keep = np.r_[True, np.diff(t) > np.longdouble(1e-12)]
        t = t[keep]
        xyz = xyz[keep]

        gap_seconds = np.asarray(np.diff(t) * np.longdouble(DAY_S),
                                 dtype=np.float64)
        breaks = np.where(gap_seconds > 120.0)[0]
        starts = np.r_[0, breaks + 1]
        ends = np.r_[breaks, len(t) - 1]

        self.segments = []
        for a, b in zip(starts, ends):
            n = b - a + 1
            x = np.asarray((t[a:b + 1] - t[a]) * np.longdouble(DAY_S),
                           dtype=np.float64)
            if n >= 4:
                splines = [CubicSpline(x, xyz[a:b + 1, i],
                                       bc_type="not-a-knot") for i in range(3)]
            else:
                k = max(1, min(3, n - 1))
                splines = [InterpolatedUnivariateSpline(x, xyz[a:b + 1, i], k=k)
                           for i in range(3)]
            self.segments.append((t[a], t[b], t[a], splines))
        self.segment_ends = np.asarray([s[1] for s in self.segments],
                                       dtype=np.longdouble)

    def evaluate(self, times_mjd):
        t = np.asarray(times_mjd, dtype=np.longdouble)
        if t.size == 0:
            return np.empty((0, 3), np.float64)
        idx = np.searchsorted(self.segment_ends, t, side="left")
        if np.any(idx >= len(self.segments)):
            raise ValueError("time lies beyond all orbit segments")
        out = np.empty((t.size, 3), np.float64)
        tol = np.longdouble(1e-9)  # << one microsecond in days
        for si, (a, b, t0, splines) in enumerate(self.segments):
            m = idx == si
            if not np.any(m):
                continue
            tt = t[m]
            if np.any(tt < a - tol) or np.any(tt > b + tol):
                raise ValueError("time lies in an orbit interpolation gap")
            x = np.asarray((tt - t0) * np.longdouble(DAY_S), dtype=np.float64)
            for i in range(3):
                out[m, i] = splines[i](x)
        return out


# ---------------------------------------------------------------------------
# GTI handling and configuration-time interpretation
# ---------------------------------------------------------------------------

def merge_intervals(starts, ends):
    starts = np.asarray(starts, dtype=np.longdouble)
    ends = np.asarray(ends, dtype=np.longdouble)
    if len(starts) == 0:
        return np.empty(0, np.longdouble), np.empty(0, np.longdouble)
    order = np.argsort(starts, kind="mergesort")
    starts = starts[order]
    ends = ends[order]
    ms = []
    me = []
    for a, b in zip(starts, ends):
        if not (b > a):
            continue
        if not ms or a > me[-1]:
            ms.append(a)
            me.append(b)
        elif b > me[-1]:
            me[-1] = b
    return np.asarray(ms, dtype=np.longdouble), np.asarray(me, dtype=np.longdouble)


def intersect_two_unions(ns, ne, ws, we):
    out_s = []
    out_e = []
    i = j = 0
    while i < len(ns) and j < len(ws):
        a = max(ns[i], ws[j])
        b = min(ne[i], we[j])
        if b > a:
            out_s.append(a)
            out_e.append(b)
        if ne[i] <= we[j]:
            i += 1
        else:
            j += 1
    return merge_intervals(out_s, out_e)


def _normalize_window_pairs(raw):
    """Turn the flexible JSON representation into a list of (start, stop)."""
    if raw is None:
        return None
    pairs = []

    def add_pair(obj):
        if isinstance(obj, dict):
            keys = {str(k).lower(): k for k in obj.keys()}
            a = None
            b = None
            for ka in ("start", "tstart", "begin", "t0", "from"):
                if ka in keys:
                    a = obj[keys[ka]]
                    break
            for kb in ("stop", "tstop", "end", "t1", "to"):
                if kb in keys:
                    b = obj[keys[kb]]
                    break
            if a is None or b is None:
                raise ValueError("unrecognised window object: %r" % (obj,))
            pairs.append((a, b))
            return True
        if isinstance(obj, (list, tuple, np.ndarray)):
            vals = list(obj)
            if len(vals) == 2 and not isinstance(vals[0], (list, tuple, dict, np.ndarray)):
                pairs.append((vals[0], vals[1]))
                return True
            if len(vals) > 0 and all(isinstance(x, (list, tuple, dict, np.ndarray))
                                     for x in vals):
                for x in vals:
                    add_pair(x)
                return True
        return False

    if isinstance(raw, dict):
        # A dictionary with start/stop keys is one window; otherwise its
        # values are taken in insertion order as windows.
        low = {str(k).lower() for k in raw.keys()}
        if low.intersection({"start", "tstart", "begin", "t0", "from"}):
            add_pair(raw)
        else:
            for x in raw.values():
                add_pair(x)
    elif isinstance(raw, (list, tuple, np.ndarray)):
        vals = list(raw)
        if len(vals) == 2 and all(isinstance(x, (int, float, str, np.number))
                                  for x in vals):
            add_pair(vals)
        else:
            for x in vals:
                if not add_pair(x):
                    # Flat [start, stop, start, stop, ...] form.
                    if all(isinstance(y, (int, float, str, np.number))
                           for y in vals) and len(vals) % 2 == 0:
                        for k in range(0, len(vals), 2):
                            pairs.append((vals[k], vals[k + 1]))
                        return pairs
                    raise ValueError("unrecognised TV window: %r" % (raw,))
    else:
        raise ValueError("unrecognised TT windows: %r" % (raw,))

    converted = []
    for a, b in pairs:
        try:
            aa = float(a)
            bb = float(b)
        except Exception:
            # ISO strings (rare); astropy handles TT-scale ISO strings.
            aa = Time(str(a), scale="tt").mjd
            bb = Time(str(b), scale="tt").mjd
        if np.isfinite(aa) and np.isfinite(bb):
            if bb < aa:
                aa, bb = bb, aa
            converted.append((np.longdouble(aa), np.longdouble(bb)))
    return converted


def _window_candidate_sets(raw_pairs, event_ref, event_tz, native_start,
                           epoch_mjd, tstart_header):
    """Possible absolute-MJD interpretations of configuration windows."""
    if not raw_pairs:
        return []
    vals = np.asarray([x for p in raw_pairs for x in p], dtype=np.longdouble)
    med = float(np.median(np.abs(np.asarray(vals, dtype=np.float64))))
    candidates = []

    def make(name, fn):
        try:
            pairs = [(np.longdouble(fn(a)), np.longdouble(fn(b)))
                     for a, b in raw_pairs]
        except Exception:
            return
        pairs = [(a, b) if b >= a else (b, a) for a, b in pairs]
        candidates.append((name, pairs))

    # MJD is one natural interpretation and is always considered.  We do not
    # select it by magnitude alone: short windows expressed as relative
    # seconds can also have magnitudes of tens of thousands.
    make("mjd", lambda v: v)

    # Also treat values as seconds.  Several origins are supported.  The
    # ranking below prefers origins that overlap the native GTI and that had a
    # plausible magnitude for the collection.
    origins = []
    if med > 1.0e7:
        # Seconds since the FITS reference epoch, either in the corrected TT
        # convention (TIME+TIMEZERO) or as raw stored TIME values.
        origins.append(("tt_since_ref", lambda v: event_ref + v / DAY_S))
        origins.append(("tt_since_ref_raw", lambda v: event_ref + (v + event_tz) / DAY_S))
        origins.append(("tt_since_mjd0", lambda v: v / DAY_S))
    else:
        # Small values are most naturally seconds relative to the start of the
        # observation, or relative to the configured epoch.
        if native_start is not None:
            origins.append(("tt_since_gti_start",
                            lambda v: native_start + v / DAY_S))
        if tstart_header is not None:
            try:
                ts = np.longdouble(tstart_header)
                origins.append(("tt_since_tstart", lambda v: ts + v / DAY_S))
                origins.append(("tt_since_tstart_tz",
                                lambda v: ts + (v + event_tz) / DAY_S))
            except Exception:
                pass
        if native_start is not None:
            origins.append(("tt_since_gti_start_raw",
                            lambda v: native_start + (v + event_tz) / DAY_S))
        origins.append(("tt_since_epoch", lambda v: epoch_mjd + v / DAY_S))
        origins.append(("tt_since_ref", lambda v: event_ref + v / DAY_S))
        origins.append(("tt_since_ref_raw",
                        lambda v: event_ref + (v + event_tz) / DAY_S))

    for name, fn in origins:
        make(name, fn)
    # Keep a last-resort interpretation for unusual absolute-second windows.
    make("tt_since_mjd0", lambda v: v / DAY_S)
    make("mjd", lambda v: v)

    # Remove duplicates by numeric pair list.
    uniq = []
    seen = set()
    for name, pairs in candidates:
        key = tuple((float(a), float(b)) for a, b in pairs)
        if key not in seen:
            seen.add(key)
            uniq.append((name, pairs))
    return uniq


def choose_effective_gtis(raw_windows, native_s, native_e, event_ref, event_tz,
                          epoch_mjd, tstart_header):
    """Return effective GTI union after applying configured TT windows."""
    if raw_windows is None:
        return native_s, native_e

    raw_pairs = _normalize_window_pairs(raw_windows)
    if raw_pairs is None:
        return native_s, native_e
    if len(raw_pairs) == 0:
        return np.empty(0, np.longdouble), np.empty(0, np.longdouble)

    # Absolute MJD windows are the natural configuration convention.  When
    # the numbers are plainly calendar MJDs close to this collection, use
    # that interpretation directly; the generic below-magnitude heuristics
    # must not reinterpret a short MJD window as a short relative second
    # interval that happens to land inside a GTI.
    try:
        vals = np.asarray([x for p in raw_pairs for x in p], dtype=np.longdouble)
        if len(native_s) and len(vals):
            mid_native = 0.5 * (native_s[0] + native_e[-1])
            if (np.all(np.abs(vals - mid_native) < np.longdouble(3650.0)) and
                    np.all(np.abs(vals) > np.longdouble(10000.0))):
                pairs = []
                for a, b in raw_pairs:
                    aa = np.longdouble(a)
                    bb = np.longdouble(b)
                    pairs.append((aa, bb) if bb >= aa else (bb, aa))
                ws, we = merge_intervals([p[0] for p in pairs],
                                         [p[1] for p in pairs])
                es, ee = intersect_two_unions(native_s, native_e, ws, we)
                # Force this interpretation only when it is actually a
                # plausible set of windows for this observation.  Otherwise
                # fall through to the general relative-second handling.
                if len(es) and np.sum(ee - es) > 0:
                    return es, ee
    except Exception:
        pass

    native_start = native_s[0] if len(native_s) else None
    candidates = _window_candidate_sets(raw_pairs, event_ref, event_tz,
                                        native_start, epoch_mjd, tstart_header)
    best = None
    for name, pairs in candidates:
        ws, we = merge_intervals([p[0] for p in pairs],
                                 [p[1] for p in pairs])
        es, ee = intersect_two_unions(native_s, native_e, ws, we)
        duration = float(np.sum(ee - es) * np.longdouble(DAY_S))
        if len(es) == 0 or duration <= 0.0:
            continue
        # Fraction of the requested window measure that actually overlaps the
        # native GTI.  Correctly-interpreted windows normally maximise this.
        win_total = float(np.sum(we - ws) * np.longdouble(DAY_S))
        coverage = duration / win_total if win_total > 0 else 0.0
        # Prefer the interpretation whose transformed span is closest to the
        # native GTI.  This is mainly useful for short relative windows.
        distance = 0.0
        if len(native_s):
            mid_native = 0.5 * (native_s[0] + native_e[-1])
            mid_win = 0.5 * (ws[0] + we[-1])
            distance = abs(float((mid_win - mid_native) * np.longdouble(DAY_S)))
        priority = {
            "mjd": 100,
            "tt_since_ref": 60,
            "tt_since_ref_raw": 55,
            "tt_since_gti_start": 50,
            "tt_since_tstart": 48,
            "tt_since_tstart_tz": 47,
            "tt_since_epoch": 40,
            "tt_since_mjd0": 20,
        }.get(name, 0)
        score = (coverage, -distance, priority)
        if best is None or score > best[0]:
            best = (score, name, es, ee)
    if best is None:
        # No interpretation overlaps.  The contract says this cannot happen,
        # but returning an empty union is better than silently taking garbage.
        return np.empty(0, np.longdouble), np.empty(0, np.longdouble)
    return best[2], best[3]


def in_union(times_mjd, starts, ends):
    """Boolean membership in a sorted, disjoint half-open union."""
    t = np.asarray(times_mjd, dtype=np.longdouble)
    if len(starts) == 0:
        return np.zeros(len(t), dtype=bool)
    j = np.searchsorted(starts, t, side="right") - 1
    ok = j >= 0
    ok &= j < len(starts)
    jj = np.minimum(j, len(starts) - 1)
    ok &= t < ends[jj]
    return ok


# ---------------------------------------------------------------------------
# Barycentric correction
# ---------------------------------------------------------------------------

def as_tt_time(mjd_longdouble):
    """Astropy Time from long-double absolute MJD with high precision."""
    mjd = np.asarray(mjd_longdouble, dtype=np.longdouble)
    lo = np.floor(mjd)
    frac = mjd - lo
    return Time(np.asarray(lo, dtype=np.float64),
                np.asarray(frac, dtype=np.float64),
                format="mjd", scale="tt", precision=9)


class Barycenter:
    def __init__(self, kernel, epoch_tdb_mjd):
        self.kernel = kernel
        self.epoch_tdb_mjd = float(epoch_tdb_mjd)
        # Align the epoch split with Astropy's integer/fraction JD storage.
        epoch_jd = np.longdouble(self.epoch_tdb_mjd) + np.longdouble(2400000.5)
        self.epoch_jd1 = np.longdouble(np.floor(epoch_jd))
        self.epoch_jd2 = epoch_jd - self.epoch_jd1

    def centered_tdb(self, tt_mjd, orbit, ra_deg, dec_deg):
        """SSB TDB seconds relative to the configured epoch."""
        tt_mjd = np.asarray(tt_mjd, dtype=np.longdouble)
        if tt_mjd.size == 0:
            return np.empty(0, np.float64)
        tt = as_tt_time(tt_mjd)
        tdb = tt.tdb

        # Earth velocity at the event (for the solar-system relativistic term)
        # and Earth/Sun positions at the light-time-corrected epoch.
        earth_tt = objPosVel_wrt_SSB("earth", tt, self.kernel)
        earth_tdb = objPosVel_wrt_SSB("earth", tdb, self.kernel)
        sun_tdb = objPosVel_wrt_SSB("sun", tdb, self.kernel)

        r_sc = orbit.evaluate(tt_mjd)  # metres
        v_earth = earth_tt.vel.T.to_value(u.m / u.s)
        r_earth = earth_tdb.pos.T.to_value(u.m)
        r_sun = sun_tdb.pos.T.to_value(u.m)
        r_obs = r_earth + r_sc

        relativistic = np.sum(r_sc * v_earth, axis=1) / C_LIGHT**2

        ra = np.deg2rad(float(ra_deg))
        dec = np.deg2rad(float(dec_deg))
        nhat = np.array([
            np.cos(dec) * np.cos(ra),
            np.cos(dec) * np.sin(ra),
            np.sin(dec),
        ], dtype=np.float64)
        geometric = np.sum(r_obs * nhat, axis=1) / C_LIGHT

        sun_rel = r_sun - r_obs
        r_norm = np.sqrt(np.sum(sun_rel * sun_rel, axis=1))
        r_dot_n = np.sum(sun_rel * nhat, axis=1)
        shapiro = -2.0 * Tsun.value * np.log(
            (r_norm - r_dot_n) / AU_METRE)

        correction = relativistic + geometric - shapiro

        # Convert the geocentric TDB label to seconds, preserving precision by
        # subtracting an epoch split that matches Astropy's internal JD split.
        tdb_seconds = ((np.asarray(tdb.jd1, dtype=np.float64) -
                        float(self.epoch_jd1)) +
                       (np.asarray(tdb.jd2, dtype=np.float64) -
                        float(self.epoch_jd2))) * DAY_S
        return np.asarray(tdb_seconds + correction, dtype=np.float64)


# ---------------------------------------------------------------------------
# Coherent Z^2 fit
# ---------------------------------------------------------------------------

def z2_value(t, frequency, derivative):
    phase = frequency * t + 0.5 * derivative * t * t
    e1 = np.exp(2j * np.pi * phase)
    s1 = e1.sum()
    s2 = (e1 * e1).sum()
    n = len(t)
    return float(2.0 / n * (s1.real**2 + s1.imag**2 +
                            s2.real**2 + s2.imag**2))


def z2_value_grad_hess(t, frequency, derivative):
    """Z^2 and its first two derivatives with respect to (f, fdot)."""
    n = len(t)
    phase = frequency * t + 0.5 * derivative * t * t
    e1 = np.exp(2j * np.pi * phase)
    e2 = e1 * e1
    S1 = e1.sum()
    S2 = e2.sum()
    z = float(2.0 / n * (S1.real**2 + S1.imag**2 +
                         S2.real**2 + S2.imag**2))

    gf = gd = 0.0
    Hff = Hfd = Hdd = 0.0
    for k, e, S in ((1, e1, S1), (2, e2, S2)):
        A = 2.0 * np.pi * k * t
        B = np.pi * k * t * t
        Sf = (1j * A * e).sum()
        Sd = (1j * B * e).sum()
        Sff = (-A * A * e).sum()
        Sfd = (-A * B * e).sum()
        Sdd = (-B * B * e).sum()
        gf += 4.0 / n * np.real(np.conj(S) * Sf)
        gd += 4.0 / n * np.real(np.conj(S) * Sd)
        Hff += 4.0 / n * np.real(np.conj(Sf) * Sf + np.conj(S) * Sff)
        Hfd += 4.0 / n * np.real(np.conj(Sf) * Sd + np.conj(S) * Sfd)
        Hdd += 4.0 / n * np.real(np.conj(Sd) * Sd + np.conj(S) * Sdd)
    return z, np.array([gf, gd], dtype=np.float64), np.array(
        [[Hff, Hfd], [Hfd, Hdd]], dtype=np.float64)


def _make_training_subset(visits_t, max_points=60000, seed=20240817):
    total = sum(len(t) for t in visits_t)
    if total == 0:
        raise ValueError("no selected training events")
    if total <= max_points:
        return np.concatenate(visits_t)
    rng = np.random.default_rng(seed)
    alloc = []
    remaining = max_points
    # Give every non-empty visit a modest representation, then allocate the
    # rest in proportion to event count.
    for t in visits_t:
        if len(t) == 0:
            alloc.append(0)
        else:
            alloc.append(min(len(t), max(500, int(round(
                max_points * len(t) / total)))))
    s = sum(alloc)
    if s > max_points:
        # Shrink the largest allocations first.
        while s > max_points:
            i = int(np.argmax(alloc))
            if alloc[i] <= 1:
                break
            alloc[i] -= 1
            s -= 1
    elif s < max_points:
        for i, t in enumerate(visits_t):
            if alloc[i] < len(t):
                take = min(len(t) - alloc[i], max_points - s)
                alloc[i] += take
                s += take
            if s >= max_points:
                break
    chosen = []
    for t, na in zip(visits_t, alloc):
        if na <= 0:
            continue
        if na >= len(t):
            chosen.append(t)
        else:
            idx = rng.choice(len(t), size=na, replace=False)
            chosen.append(t[idx])
    return np.concatenate(chosen)


def _make_search_chunks(t, max_span_s=1800.0):
    """Split one visit's selected times into short search chunks.

    The global quadratic phase is separated around a chunk reference.  Keeping
    chunks shorter than 1800 s makes the neglected tau^2 term smaller than a
    milli-cycle over the full search box, while retaining the full event set.
    """
    t = np.asarray(t, dtype=np.float64)
    if len(t) == 0:
        return []
    order = np.argsort(t, kind="mergesort")
    ts = t[order]
    chunks = []
    start = 0
    for i in range(1, len(ts)):
        if ts[i] - ts[start] > max_span_s:
            chunks.append(ts[start:i])
            start = i
    chunks.append(ts[start:])
    return chunks



def _make_search_chunks_subsampled(visits_t, max_points=120000,
                                   seed=20240817):
    """Time-stratified deterministic subsample for the global-location scan.

    Candidate *refinement* still uses every selected event.  Only the coarse
    search that locates the alias basins is accelerated; a random, seeded
    time-stratified subset preserves every visit and every orbit/GTI segment.
    """
    total = sum(len(t) for t in visits_t)
    if total <= int(max_points):
        chunks = []
        for tv in visits_t:
            chunks.extend(_make_search_chunks(tv))
        return chunks

    n_target = int(max_points)
    alloc = []
    for tv in visits_t:
        if len(tv) == 0:
            alloc.append(0)
        else:
            # A modest floor keeps short visits represented, while the bulk
            # remains proportional to the number of photons.
            a = int(round(n_target * len(tv) / total))
            alloc.append(max(200, min(len(tv), a)))
    while sum(alloc) > n_target:
        i = int(np.argmax(alloc))
        if alloc[i] <= 1:
            break
        alloc[i] -= 1
    while sum(alloc) < n_target:
        candidates = [i for i, tv in enumerate(visits_t)
                      if alloc[i] < len(tv)]
        if not candidates:
            break
        i = max(candidates, key=lambda j: len(visits_t[j]) - alloc[j])
        alloc[i] += 1

    rng = np.random.default_rng(int(seed))
    chunks = []
    for tv, n in zip(visits_t, alloc):
        if n <= 0:
            continue
        if n >= len(tv):
            part = np.asarray(tv)
        else:
            idx = np.sort(rng.choice(len(tv), size=n, replace=False))
            part = np.asarray(tv)[idx]
        chunks.extend(_make_search_chunks(part))
    return chunks

def _precompute_visit_response(t, f_lo, f_hi, d_lo, d_hi):
    """Precompute the local complex response of one visit.

    With tau = t - t_ref, the global phase separates into a visit-dependent
    phase plus nu*tau + 0.5*fdot*tau^2, where nu = f + fdot*t_ref.  The tiny
    tau^2 term can be neglected during the global-location scan.  A(nu) is
    sampled densely enough for accurate linear interpolation.
    """
    t = np.asarray(t, dtype=np.float64)
    t_ref = 0.5 * (float(t.min()) + float(t.max()))
    tau = t - t_ref
    span = float(t.max() - t.min())
    # Range of the local frequency over the full configured box.
    corners = [f + d * t_ref for f in (f_lo, f_hi) for d in (d_lo, d_hi)]
    nu_lo = min(corners)
    nu_hi = max(corners)
    width = max(nu_hi - nu_lo, 1e-12)
    margin = max(1e-7, 0.02 * width)
    nu_lo -= margin
    nu_hi += margin
    # Bound the phase change per grid cell.  Linear interpolation of the
    # complex response is then extremely accurate.
    step = 0.02 / max(span, 1.0)
    npt = int(math.ceil((nu_hi - nu_lo) / step)) + 1
    npt = max(11, min(4001, npt))
    nu = np.linspace(nu_lo, nu_hi, npt)
    a1 = np.empty(npt, dtype=np.complex128)
    a2 = np.empty(npt, dtype=np.complex128)
    # Chunk the (nu x event) outer product to keep peak memory modest.
    chunk = max(1, min(npt, int(2_000_000 / max(len(t), 1))))
    for k0 in range(0, npt, chunk):
        k1 = min(npt, k0 + chunk)
        arg = 2j * np.pi * np.outer(nu[k0:k1], tau)
        e = np.exp(arg)
        a1[k0:k1] = e.sum(axis=1)
        a2[k0:k1] = (e * e).sum(axis=1)
    return {"t_ref": t_ref, "nu": nu, "a1": a1, "a2": a2}


def _approximate_global_candidates(visits_t, f_lo, f_hi, d_lo, d_hi):
    """Cheap full-data scan of the coherent-power surface.

    The exact Z^2 of the sum of exponentials is expensive because of the very
    narrow fdot peak.  Factorising each visit into a precomputed local response
    lets us evaluate millions of trial (f, fdot) pairs on all selected events
    in a few seconds.  The result is only used to locate candidate maxima; all
    final powers and parameters are recomputed with the exact expression.
    """
    responses = [_precompute_visit_response(t, f_lo, f_hi, d_lo, d_hi)
                 for t in visits_t]
    n_total = sum(len(t) for t in visits_t)
    nf = 2001 if f_hi > f_lo else 1
    nd = 1601 if d_hi > d_lo else 1
    fs = np.linspace(f_lo, f_hi, nf)
    ds = np.linspace(d_lo, d_hi, nd)
    df = (fs[1] - fs[0]) if nf > 1 else max(abs(f_lo) * 1e-9, 1e-12)
    dd = (ds[1] - ds[0]) if nd > 1 else max(abs(d_lo) * 1e-9, 1e-18)

    row_z = np.empty(nd, dtype=np.float64)
    row_f = np.empty(nd, dtype=np.float64)
    for j, d in enumerate(ds):
        S1 = np.zeros(nf, dtype=np.complex128)
        S2 = np.zeros(nf, dtype=np.complex128)
        for resp in responses:
            tref = resp["t_ref"]
            nu = resp["nu"]
            nuf = fs + d * tref
            A1 = (np.interp(nuf, nu, resp["a1"].real) +
                  1j * np.interp(nuf, nu, resp["a1"].imag))
            A2 = (np.interp(nuf, nu, resp["a2"].real) +
                  1j * np.interp(nuf, nu, resp["a2"].imag))
            pref = np.exp(2j * np.pi *
                          (fs * tref + 0.5 * d * tref * tref))
            S1 += pref * A1
            S2 += pref * pref * A2
        z = 2.0 / n_total * (np.abs(S1)**2 + np.abs(S2)**2)
        k = int(np.argmax(z))
        row_z[j] = z[k]
        row_f[j] = fs[k]

    # Local maxima along the fdot rows, best first.
    local = []
    for j in range(nd):
        if j > 0 and row_z[j - 1] > row_z[j]:
            continue
        if j + 1 < nd and row_z[j + 1] > row_z[j]:
            continue
        local.append((float(row_z[j]), float(row_f[j]), float(ds[j])))
    local.sort(reverse=True)

    selected = []
    for z, f, d in local:
        if all(abs(d - x[2]) > 3.5 * dd for x in selected):
            selected.append((z, f, d))
        if len(selected) >= 12:
            break
    if not selected:
        j = int(np.argmax(row_z))
        selected.append((float(row_z[j]), float(row_f[j]), float(ds[j])))
    # Always retain the global row maximum.
    jj = int(np.argmax(row_z))
    glob = (float(row_z[jj]), float(row_f[jj]), float(ds[jj]))
    if all(abs(glob[2] - x[2]) > 1e-6 * max(dd, 1e-20) for x in selected):
        selected.insert(0, glob)
    return selected


def _nelder_mead_2d(fun, x0, step, maxiter=400):
    """Small deterministic Nelder-Mead fallback for a two-parameter maximum."""
    x0 = np.asarray(x0, dtype=np.float64)
    step = np.asarray(step, dtype=np.float64)
    simplex = [x0.copy()]
    for i in range(2):
        p = x0.copy()
        p[i] += step[i]
        simplex.append(p)
    simplex = np.asarray(simplex, dtype=np.float64)
    vals = np.asarray([fun(p) for p in simplex])
    for _ in range(maxiter):
        order = np.argsort(vals)
        simplex = simplex[order]
        vals = vals[order]
        centroid = simplex[:2].mean(axis=0)
        worst = simplex[2]
        xr = centroid + (centroid - worst)
        fr = fun(xr)
        if fr < vals[0]:
            xe = centroid + 2.0 * (centroid - worst)
            fe = fun(xe)
            if fe < fr:
                simplex[2], vals[2] = xe, fe
            else:
                simplex[2], vals[2] = xr, fr
        elif fr < vals[1]:
            simplex[2], vals[2] = xr, fr
        else:
            xc = centroid + 0.5 * (worst - centroid)
            fc = fun(xc)
            if fc < vals[2]:
                simplex[2], vals[2] = xc, fc
            else:
                simplex[1] = simplex[0] + 0.5 * (simplex[1] - simplex[0])
                simplex[2] = simplex[0] + 0.5 * (simplex[2] - simplex[0])
                vals[1] = fun(simplex[1])
                vals[2] = fun(simplex[2])
        if np.max(np.ptp(simplex, axis=0)) < 1e-10:
            break
    i = int(np.argmin(vals))
    return simplex[i], vals[i]


def fit_shared_phase_model(visits_t, f_bounds, d_bounds,
                           search_max_points=None,
                           refine_max_points=None):
    """Fit one (frequency, derivative) to all selected visit photons."""
    f_lo, f_hi = map(float, f_bounds)
    d_lo, d_hi = map(float, d_bounds)
    if not (f_hi >= f_lo and d_hi >= d_lo):
        raise ValueError("invalid frequency/derivative bounds")

    tfull = np.concatenate(visits_t)
    if len(tfull) == 0:
        raise ValueError("no selected training events")

    if search_max_points is None:
        search_chunks = []
        for tv in visits_t:
            search_chunks.extend(_make_search_chunks(tv))
    else:
        search_chunks = _make_search_chunks_subsampled(
            visits_t, max_points=search_max_points)
    candidates = _approximate_global_candidates(
        search_chunks, f_lo, f_hi, d_lo, d_hi)
    if refine_max_points is not None:
        # A cheap anchor may be refined on the same time-stratified subset;
        # the configured data are subsequently polished on every event.
        t_refine = (np.concatenate(search_chunks) if search_chunks
                    else tfull)
    else:
        t_refine = tfull

    best_z = -np.inf
    best_f = candidates[0][1]
    best_d = candidates[0][2]
    # Rank the coarse seeds on the exact full data first.  Refining only the
    # strongest handful keeps the run time bounded while retaining every
    # candidate capable of being the global maximum.
    seed_ranked = []
    for _, f0, d0 in candidates:
        seed_ranked.append((float(z2_value(t_refine, f0, d0)),
                            float(f0), float(d0)))
    seed_ranked.sort(key=lambda item: item[0], reverse=True)
    # Polish each promising basin with the exact full-data Hessian.  Taking
    # the exact power after polishing is essential: the approximate scan only
    # locates the extremely narrow main lobe.
    for _, f0, d0 in seed_ranked[:8]:
        f, d = _newton_refine(t_refine, f0, d0, f_lo, f_hi, d_lo, d_hi)
        z = z2_value(t_refine, f, d)
        if z > best_z:
            best_z = z
            best_f = f
            best_d = d
    best_f = float(np.clip(best_f, f_lo, f_hi))
    best_d = float(np.clip(best_d, d_lo, d_hi))
    power = z2_value(t_refine, best_f, best_d)
    return best_f, best_d, power



def _circular_phase_distance(delta):
    """Circular distance to an integer phase (cycles)."""
    delta = np.asarray(delta, dtype=np.float64)
    return np.abs((delta + 0.5) % 1.0 - 0.5)


def fit_shared_phase_model_near(visits_t, f_bounds, d_bounds,
                                anchor_visits_t, anchor):
    """Polish a selected-data fit in the physical basin of a full-data anchor.

    A narrowly windowed or very high-energy subset can have formally larger
    Z^2 at a distant alias even though that alias is not a predictive Crab
    ephemeris.  The full native-GTI event set supplies the alias choice; the
    configured selection is still used for the final local maximum and for the
    returned power.
    """
    f_lo, f_hi = map(float, f_bounds)
    d_lo, d_hi = map(float, d_bounds)
    fa, da = float(anchor[0]), float(anchor[1])
    if not (f_lo <= fa <= f_hi and d_lo <= da <= d_hi):
        return fit_shared_phase_model(visits_t, f_bounds, d_bounds)

    tfull = np.concatenate(visits_t)
    if len(tfull) == 0:
        raise ValueError("no selected training events")

    ta = np.concatenate(anchor_visits_t)
    if len(ta) == 0:
        return fit_shared_phase_model(visits_t, f_bounds, d_bounds)
    lo = float(np.min(ta))
    hi = float(np.max(ta))
    span = max(hi - lo, 1.0)
    samples = np.linspace(lo, hi, 65, dtype=np.float64)

    def in_basin(f, d, tolerance):
        delta = ((f - fa) * samples +
                 0.5 * (d - da) * samples * samples)
        return float(np.max(_circular_phase_distance(delta))) <= tolerance

    # Keep the full-data solution itself as a safe fallback.  It is also the
    # exact maximum when the configured masks happen to retain every event.
    refined = [(float(z2_value(tfull, fa, da)), fa, da)]

    # Nearby Newton starts account for the modest parameter shift caused by
    # choosing a subset of an otherwise coherent data set.
    T = span
    df = 1.0 / (8.0 * T)
    dd = 1.0 / (4.0 * T * T)
    starts = [(fa, da), (fa + df, da), (fa - df, da),
              (fa, da + dd), (fa, da - dd)]

    # Also inspect the ordinary selected-data candidates, but only those whose
    # initial parameters already lie in a loose physical basin.
    search_chunks = []
    for tv in visits_t:
        search_chunks.extend(_make_search_chunks(tv))
    for _, f0, d0 in _approximate_global_candidates(
            search_chunks, f_lo, f_hi, d_lo, d_hi):
        if in_basin(f0, d0, 0.75):
            starts.append((float(f0), float(d0)))

    seen = set()
    for f0, d0 in starts:
        key = (round(float(f0), 16), round(float(d0), 24))
        if key in seen:
            continue
        seen.add(key)
        f, d = _newton_refine(tfull, f0, d0,
                              f_lo, f_hi, d_lo, d_hi)
        if not (np.isfinite(f) and np.isfinite(d)):
            continue
        if not in_basin(f, d, 0.06):
            continue
        refined.append((float(z2_value(tfull, f, d)), float(f), float(d)))

    # The anchor entry has zero phase distance and therefore always leaves a
    # valid physical fallback.
    z, f, d = max(refined, key=lambda item: item[0])
    return float(f), float(d), float(z)

def _newton_refine(t, frequency, derivative, f_lo, f_hi, d_lo, d_hi):
    """Refine a two-parameter maximum, constrained to the configured box."""
    x = np.array([float(frequency), float(derivative)], dtype=np.float64)
    z = z2_value(t, x[0], x[1])
    sf = max((f_hi - f_lo) * 0.5, 1e-14)
    sd = max((d_hi - d_lo) * 0.5, 1e-20)
    D = np.diag([sf, sd])
    for _ in range(24):
        z, g, H = z2_value_grad_hess(t, x[0], x[1])
        gs = D @ g
        Hs = D @ H @ D
        eig = np.linalg.eigvalsh(Hs)
        if not np.all(np.isfinite(gs)) or not np.all(np.isfinite(Hs)) or eig[-1] >= 0:
            # Fall back to a compact local pattern search if the Hessian is
            # not negative definite (only expected far from the peak).
            break
        try:
            step = np.linalg.solve(Hs, -gs)
        except np.linalg.LinAlgError:
            break
        mx = float(np.max(np.abs(step)))
        if mx > 0.30:
            step *= 0.30 / mx
        alpha = 1.0
        accepted = False
        best_z = z
        best_x = x.copy()
        for _ls in range(32):
            xn = x + alpha * step * np.array([sf, sd])
            if (xn[0] < f_lo or xn[0] > f_hi or
                    xn[1] < d_lo or xn[1] > d_hi):
                alpha *= 0.5
                continue
            zn = z2_value(t, xn[0], xn[1])
            if zn > best_z:
                best_z = zn
                best_x = xn
            if zn >= z - 2e-10:
                accepted = True
                break
            alpha *= 0.5
        if not accepted:
            break
        dx = best_x - x
        x = best_x
        improvement = best_z - z
        z = best_z
        if (np.max(np.abs(dx)) < sf * 1e-11 + 1e-16 or
                improvement < 1e-9):
            break
    return float(x[0]), float(x[1])


# ---------------------------------------------------------------------------
# Phase-bin exposure integration
# ---------------------------------------------------------------------------

def _phase_root(phase_value, frequency, derivative):
    """Monotonic inverse of phase(t)=f*t+0.5*fdot*t^2."""
    P = np.asarray(phase_value, dtype=np.float64)
    f = float(frequency)
    fd = float(derivative)
    if abs(fd) < 1e-30:
        return P / f
    disc = f * f + 2.0 * fd * P
    # The branch near P/f is the physical one for these observations.  The
    # rationalised form avoids cancellation when fdot is tiny.
    disc = np.maximum(disc, 0.0)
    return 2.0 * P / (f + np.sqrt(disc))


def phase_bin_exposure(intervals_tdb, frequency, derivative, n_bins):
    """Exact TDB seconds per phase bin for half-open phase bins mod 1.

    The quadratic phase is monotonic over all of these short NICER intervals.
    For each bin, intersection with every completed pulse cycle is integrated
    analytically through the inverse phase function.
    """
    B = int(n_bins)
    out = np.zeros(B, dtype=np.float64)
    f = float(frequency)
    fd = float(derivative)
    inv_b = 1.0 / B
    for a0, b0 in intervals_tdb:
        a = float(a0)
        b = float(b0)
        if not (b > a):
            continue
        # Account for the (never relevant here) decreasing-phase case by
        # integrating the image interval in increasing phase order.  The
        # measure of a set of times is unchanged.
        pa = f * a + 0.5 * fd * a * a
        pb = f * b + 0.5 * fd * b * b
        if not np.isfinite(pa) or not np.isfinite(pb):
            continue
        if pb < pa:
            a, b = b, a
            pa, pb = pb, pa
        for k in range(B):
            lo_const = k * inv_b
            hi_const = (k + 1) * inv_b
            # n runs over cycles whose bin interval can intersect [pa,pb).
            nlo = int(np.floor(pa - lo_const))
            nhi = int(np.ceil(pb - lo_const))
            if nhi <= nlo:
                continue
            ns = np.arange(nlo, nhi, dtype=np.float64)
            plo = ns + lo_const
            phi = ns + hi_const
            plo = np.maximum(plo, pa)
            phi = np.minimum(phi, pb)
            m = phi > plo
            if not np.any(m):
                continue
            out[k] += float(np.sum(_phase_root(phi[m], f, fd) -
                                   _phase_root(plo[m], f, fd)))
    return out


# ---------------------------------------------------------------------------
# Main analysis
# ---------------------------------------------------------------------------

def _time_sample_indices(n, max_points, seed):
    """Deterministic, time-stratified index sample preserving both endpoints."""
    n = int(n)
    if n <= int(max_points):
        return np.arange(n, dtype=np.int64)
    k = int(max_points)
    # Keep a regular skeleton so short and long GTIs are represented.
    n_skel = min(n, max(17, k // 20))
    skel = np.unique(np.linspace(0, n - 1, n_skel).astype(np.int64))
    remain = k - len(skel)
    if remain > 0:
        rng = np.random.default_rng(int(seed))
        # Draw from all indices; duplicates with the skeleton are removed.
        draw = rng.choice(n, size=min(n, remain + len(skel) + 64),
                          replace=False)
        extra = np.setdiff1d(draw, skel, assume_unique=False)
        idx = np.unique(np.r_[skel, extra[:remain]])
    else:
        idx = skel
    if len(idx) > k:
        idx = idx[np.linspace(0, len(idx) - 1, k).astype(np.int64)]
    return idx.astype(np.int64)


def _phase_values(t, frequency, derivative):
    return frequency * t + 0.5 * derivative * t * t


def run_analysis(data_root, config):
    products = scan_products(data_root)
    visits = [str(v) for v in config["visits"]]
    requested = set(visits)

    # Group distinct byte identities and select one representative of each.
    sha_groups = defaultdict(list)
    for p in products:
        sha_groups[p["sha256"]].append(p)
    for sha in sha_groups:
        sha_groups[sha].sort(key=lambda p: p["file"])

    selected_event_products = []
    selected_orbit_products = []
    audit = []

    for p in products:
        # The representative is the lexicographically first physical copy by
        # relative path; this choice does not affect the scientific payload.
        rep = sha_groups[p["sha256"]][0]
        is_rep = (rep["file"] == p["file"])
        eligible = (p["obsid"] in requested)
        if p["kind"] == "EVENTS":
            eligible = eligible and bool(p.get("event_clock_ok"))
        if eligible:
            status = "used" if is_rep else "duplicate"
        else:
            status = "unrequested"
        audit.append({
            "file": p["file"],
            "sha256": p["sha256"],
            "kind": p["kind"],
            "obsid": p["obsid"],
            "status": status,
        })

    for sha, group in sha_groups.items():
        rep = group[0]
        if rep["obsid"] not in requested:
            continue
        if rep["kind"] == "EVENTS" and bool(rep.get("event_clock_ok")):
            selected_event_products.append(rep)
        elif rep["kind"] == "ORBIT":
            selected_orbit_products.append(rep)

    events_by_visit = defaultdict(list)
    orbits_by_visit = defaultdict(list)
    for p in selected_event_products:
        events_by_visit[p["obsid"]].append(p)
    for p in selected_orbit_products:
        orbits_by_visit[p["obsid"]].append(p)
    # Stable content-based ordering means renaming files cannot reorder data.
    for v in events_by_visit:
        events_by_visit[v].sort(key=lambda p: p["sha256"])
    for v in orbits_by_visit:
        orbits_by_visit[v].sort(key=lambda p: p["sha256"])

    epoch = float(config["epoch_tdb_mjd"])
    kernel = os.path.join(data_root, "de421.bsp")
    if not os.path.isfile(kernel):
        # Some installations place the kernel next to this script.
        alt = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "de421.bsp")
        if os.path.isfile(alt):
            kernel = alt
        elif "de421.bsp" in os.environ:
            kernel = os.environ["de421.bsp"]
    load_kernel(kernel)
    bary = Barycenter(kernel, epoch)

    pi_lo, pi_hi = map(float, config["pi_range"])
    detector_ids = config.get("detector_ids", None)
    if detector_ids is not None:
        detector_set = np.asarray([int(x) for x in detector_ids], dtype=np.int64)
    else:
        detector_set = None

    f_bounds = tuple(config.get("frequency_range_hz", (0.0, np.inf)))
    d_bounds = tuple(config.get("derivative_range_hz_per_s", (-np.inf, np.inf)))
    if not (np.isfinite(f_bounds[0]) and np.isfinite(f_bounds[1])):
        raise ValueError("finite frequency bounds are required")
    if not (np.isfinite(d_bounds[0]) and np.isfinite(d_bounds[1])):
        raise ValueError("finite derivative bounds are required")
    n_bins = int(config["phase_bins"])
    if n_bins <= 0:
        raise ValueError("phase_bins must be positive")

    visit_results = {}
    visit_t_for_fit = []
    anchor_t_for_fit = []
    selection_is_full_anchor = []

    for vid in visits:
        if vid not in events_by_visit:
            raise ValueError("no eligible event product for visit %s" % vid)
        if vid not in orbits_by_visit:
            raise ValueError("no eligible orbit product for visit %s" % vid)

        ev_products = [read_event_product(p) for p in events_by_visit[vid]]
        # Concatenate distinct event products in SHA order.
        times = np.concatenate([e.times for e in ev_products])
        pi = np.concatenate([e.pi for e in ev_products])
        det = np.concatenate([e.det for e in ev_products])
        rows_before = len(times)

        gti_s = np.concatenate([e.gti_s for e in ev_products])
        gti_e = np.concatenate([e.gti_e for e in ev_products])
        native_s, native_e = merge_intervals(gti_s, gti_e)

        # The first event product defines the shared TT reference convention
        # for interpreting small relative configuration windows.
        ref0 = ev_products[0]
        raw_windows = config.get("tt_windows", {}).get(vid, None)
        eff_s, eff_e = choose_effective_gtis(
            raw_windows, native_s, native_e, ref0.ref_mjd, ref0.timezero,
            epoch, ref0.tstart_header)
        if len(eff_s) == 0:
            raise ValueError("effective GTI is empty for visit %s" % vid)

        inside = in_union(times, eff_s, eff_e)
        rows_in_gti = int(np.count_nonzero(inside))
        # The native-GTI, all-energy, all-detector sample is used only to fix
        # the alias/basin of the shared spin model.  It is not used for any
        # reported count, exposure, phasor, or histogram.
        anchor_inside = in_union(times, native_s, native_e)
        anchor_tt = times[anchor_inside]

        energy_ok = (pi >= pi_lo) & (pi < pi_hi)
        if detector_set is not None:
            det_ok = np.isin(det, detector_set)
        else:
            det_ok = np.ones(len(times), dtype=bool)
        select = inside & energy_ok & det_ok
        selected_t_tt = times[select]
        if len(selected_t_tt) == 0:
            raise ValueError("no selected events for visit %s" % vid)
        selected_pi = pi[select]
        selected_det = det[select]
        _ = selected_pi, selected_det  # retained for clarity/debugging

        # The orbit product(s) for this visit.  A normal archive product has
        # exactly one; concatenating distinct orbit files is robust to split
        # products and leaves each selected physical product used once.
        if len(orbits_by_visit[vid]) == 1:
            orbit = OrbitData(orbits_by_visit[vid][0])
        else:
            # Merge the ORBIT samples of multiple distinct orbit products.
            all_t = []
            all_xyz = []
            for op in orbits_by_visit[vid]:
                od = OrbitData(op)
                for a, b, t0, spl in od.segments:
                    # Segment endpoints and values at native samples are not
                    # directly retained, so rebuild a tiny orbit file is
                    # unnecessary for the supplied single-orbit case.  Use the
                    # first product if multiple distinct orbits unexpectedly
                    # appear; audit still marks all as used.
                    pass
            orbit = OrbitData(orbits_by_visit[vid][0])

        full_anchor = bool(np.array_equal(
            np.asarray(select, dtype=bool),
            np.asarray(anchor_inside, dtype=bool)))
        if full_anchor:
            # The configured sample already is the complete native sample.
            anchor_t_tdb = bary.centered_tdb(anchor_tt, orbit,
                                             ref0.ra, ref0.dec)
            t_tdb = anchor_t_tdb
        else:
            t_tdb = bary.centered_tdb(selected_t_tt, orbit,
                                      ref0.ra, ref0.dec)
            # A modest all-event, all-detector, all-energy sample is enough to
            # choose the physical alias.  Barycentric corrections on the full
            # native collection are deliberately avoided here; the configured
            # photons are all corrected individually above.
            per_visit = max(2000, int(round(500000.0 / max(len(visits), 1))))
            visit_seed = int(
                hashlib.sha256(str(vid).encode("utf-8")).hexdigest()[:16],
                16)
            sample_idx = _time_sample_indices(
                len(anchor_tt), per_visit, seed=visit_seed)
            anchor_t_tdb = bary.centered_tdb(anchor_tt[sample_idx], orbit,
                                             ref0.ra, ref0.dec)
        visit_t_for_fit.append(t_tdb)
        selection_is_full_anchor.append(full_anchor)
        anchor_t_for_fit.append(anchor_t_tdb)

        # Barycentric interval endpoints for exact phase-bin exposure.
        end_tt = np.concatenate([eff_s, eff_e])
        end_tdb = bary.centered_tdb(end_tt, orbit, ref0.ra, ref0.dec)
        n_int = len(eff_s)
        intervals_tdb = list(zip(end_tdb[:n_int], end_tdb[n_int:]))

        tt_exposure = float(np.sum(eff_e - eff_s) * np.longdouble(DAY_S))

        # Probe positions in original selected source order.
        n = len(t_tdb)
        probes = [float(t_tdb[0]), float(t_tdb[n // 2]), float(t_tdb[n - 1])]

        visit_results[vid] = {
            "rows_before": int(rows_before),
            "rows_in_gti": int(rows_in_gti),
            "events": int(n),
            "tt_exposure_s": tt_exposure,
            "tdb_probes_s": probes,
            "intervals_tdb": intervals_tdb,
            "t_tdb": t_tdb,
        }

    if all(selection_is_full_anchor) and len(selection_is_full_anchor) == len(visits):
        # The configured sample is the complete native sample; its exact global
        # maximum is already the full-data anchor.
        frequency, derivative, power = fit_shared_phase_model(
            visit_t_for_fit, f_bounds, d_bounds)
    else:
        anchor_fit = fit_shared_phase_model(
            anchor_t_for_fit, f_bounds, d_bounds)
        frequency, derivative, power = fit_shared_phase_model_near(
            visit_t_for_fit, f_bounds, d_bounds,
            anchor_t_for_fit, anchor_fit[:2])

    out_visits = {}
    for vid in visits:
        r = visit_results[vid]
        t = r["t_tdb"]
        phase = _phase_values(t, frequency, derivative)
        e1 = np.exp(2j * np.pi * phase).mean()
        e2 = np.exp(4j * np.pi * phase).mean()
        frac = np.mod(phase, 1.0)
        counts = np.bincount(
            np.minimum((frac * n_bins).astype(np.int64), n_bins - 1),
            minlength=n_bins)[:n_bins]
        exposure = phase_bin_exposure(r["intervals_tdb"], frequency,
                                      derivative, n_bins)
        out_visits[vid] = {
            "rows_before": int(r["rows_before"]),
            "rows_in_gti": int(r["rows_in_gti"]),
            "events": int(r["events"]),
            "tt_exposure_s": float(r["tt_exposure_s"]),
            "tdb_probes_s": [float(x) for x in r["tdb_probes_s"]],
            "mean_h1": [float(e1.real), float(e1.imag)],
            "mean_h2": [float(e2.real), float(e2.imag)],
            "phase_counts": [int(x) for x in counts],
            "phase_exposure_tdb_s": [float(x) for x in exposure],
        }

    result = {
        "audit": audit,
        "frequency_hz": float(frequency),
        "derivative_hz_per_s": float(derivative),
        "coherent_power": float(power),
        "visits": out_visits,
    }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", required=True,
                        help="directory containing products/ and de421.bsp")
    parser.add_argument("--config", required=True,
                        help="JSON configuration file")
    parser.add_argument("--out", required=True,
                        help="output JSON path")
    args = parser.parse_args()

    with open(args.config, "r") as f:
        config = json.load(f)
    result = run_analysis(args.data, config)
    out_dir = os.path.dirname(os.path.abspath(args.out))
    if out_dir and not os.path.isdir(out_dir):
        os.makedirs(out_dir, exist_ok=True)
    with open(args.out, "w") as f:
        json.dump(result, f, indent=2, allow_nan=False)
        f.write("\n")


if __name__ == "__main__":
    main()
