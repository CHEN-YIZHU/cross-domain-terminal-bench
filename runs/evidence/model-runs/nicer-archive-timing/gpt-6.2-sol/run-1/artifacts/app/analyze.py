#!/usr/bin/env python3
"""Audit NICER products, reduce TT events to barycentric times, and connect phase."""
import argparse
import hashlib
import json
import os
from pathlib import Path

# The grid search uses small, dense matrix products.
os.environ['OPENBLAS_NUM_THREADS'] = '1'
os.environ['MKL_NUM_THREADS'] = '1'

import numpy as np
from astropy.coordinates import get_body_barycentric, get_body_barycentric_posvel
from astropy.coordinates import solar_system_ephemeris
from astropy.io import fits
from astropy.time import Time, TimeDelta
from scipy.interpolate import CubicSpline
from scipy.ndimage import maximum_filter
from scipy.optimize import minimize

DAY = 86400.0
C = 299792458.0
AU = 149597870700.0
T_SUN = 4.925490947e-6
TAU = 2 * np.pi


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def audit_products(root, visits):
    records = []
    selected = {obs: {'EVENTS': {}, 'ORBIT': {}} for obs in visits}
    for path in sorted(p for p in root.rglob('*') if p.is_file()):
        checksum = digest(path)
        with fits.open(path, memmap=False) as hdus:
            ids = {str(h.header['OBS_ID']).strip() for h in hdus if 'OBS_ID' in h.header}
            if len(ids) != 1:
                raise ValueError(f'{path}: missing or inconsistent OBS_ID')
            obs = ids.pop()
            if 'EVENTS' in hdus and 'GTI' in hdus:
                kind = 'EVENTS'
                hdr = hdus[kind].header
                eligible = (hdr.get('TIMESYS') == 'TT' and hdr.get('TIMEREF') == 'LOCAL'
                            and hdr.get('CLOCKAPP') is True)
            elif 'ORBIT' in hdus:
                kind, eligible = 'ORBIT', True
            else:
                raise ValueError(f'{path}: not a supported NICER product')
        status = 'unrequested'
        if obs in selected:
            if not eligible:
                raise ValueError(f'{path}: incompatible clock metadata for requested observation')
            catalog = selected[obs][kind]
            status = 'duplicate' if checksum in catalog else 'used'
            catalog.setdefault(checksum, path)
        records.append(dict(file=path.relative_to(root).as_posix(), sha256=checksum,
                            kind=kind, obsid=obs, status=status))
    return records, selected


def mjdref(header):
    return (float(header['MJDREFI']), float(header['MJDREFF']))


def tt_seconds(data, header, reference):
    i, f = mjdref(header)
    offset = float(header.get('TIMEZERO', 0)) + ((i - reference[0]) + (f - reference[1])) * DAY
    return np.asarray(data, dtype=np.float64) + offset


def union(intervals):
    merged = []
    for lo, hi in sorted(intervals):
        if lo >= hi:
            continue
        if merged and lo <= merged[-1][1]:
            merged[-1][1] = max(hi, merged[-1][1])
        else:
            merged.append([lo, hi])
    return merged


class Barycenter:
    def __init__(self, sections, reference, header, epoch):
        self.ref = Time(*reference, format='mjd', scale='tt')
        self.epoch = Time(epoch, format='mjd', scale='tdb')
        ra, dec = np.deg2rad([header['RA_OBJ'], header['DEC_OBJ']])
        self.direction = np.array([np.cos(dec)*np.cos(ra), np.cos(dec)*np.sin(ra), np.sin(dec)])
        self.segments = []
        for orbit in sections:
            header, table = orbit.header, orbit.data
            times = tt_seconds(table['TIME'], header, reference)
            idx = np.argsort(times)
            times = times[idx]
            xyz = np.stack([table[c] for c in ('X', 'Y', 'Z')], axis=-1)[idx]
            cuts = np.flatnonzero(np.diff(times) > 120) + 1
            for t, p in zip(np.split(times, cuts), np.split(xyz, cuts)):
                if len(t) >= 4:
                    self.segments.append((t[0], t[-1], CubicSpline(t, p, extrapolate=False)))

    def __call__(self, times, xyz):
        result = np.empty_like(times)
        # Limit the maximum work array sizes of the ephemeris evaluation.
        for j in range(0, len(times), 65536):
            cut = slice(j, j + 65536)
            tt = self.ref + TimeDelta(times[cut], format='sec', scale='tt')
            tdb = tt.tdb
            earth, velocity = get_body_barycentric_posvel('earth', tdb)
            sun = get_body_barycentric('sun', tdb)
            position = earth.xyz.to_value('m').T + xyz[cut]
            solar = sun.xyz.to_value('m').T - position
            shapiro = -2 * T_SUN * np.log((np.linalg.norm(solar, axis=1) - solar @ self.direction) / AU)
            geometric = (position @ self.direction) / C
            einstein = np.einsum('ij,ij->i', xyz[cut], velocity.xyz.to_value('m/s').T) / C**2
            result[cut] = (tdb - self.epoch).sec + geometric + einstein - shapiro
        return result

    def position(self, lo, hi):
        for start, stop, spline in self.segments:
            if start <= lo <= hi <= stop:
                return spline
        raise ValueError(f'GTI [{lo}, {hi}) is not covered by a contiguous orbit segment')


def reduce_events(path, orbits, obs, cfg):
    with fits.open(path, memmap=False) as hdus:
        events, gti = hdus['EVENTS'], hdus['GTI']
        reference = mjdref(events.header)
        cuts = union(zip(tt_seconds(gti.data['START'], gti.header, reference),
                         tt_seconds(gti.data['STOP'], gti.header, reference)))
        windows = cfg['tt_windows'][obs]
        if windows is not None:
            cuts = union((max(lo, a), min(hi, b)) for lo, hi in cuts for a, b in union(windows))
        times = tt_seconds(events.data['TIME'], events.header, reference)
        interval = np.searchsorted(np.asarray(cuts)[:, 0], times, side='right') - 1
        in_gti = (interval >= 0) & (times < np.asarray(cuts)[:, 1][interval])
        lo, hi = cfg['pi_range']
        pi = events.data['PI']
        keep = in_gti & (lo <= pi) & (pi < hi)
        if cfg['detector_ids'] is not None:
            keep &= np.isin(events.data['DET_ID'], cfg['detector_ids'])
        meta = dict(rows_before=len(times), rows_in_gti=int(in_gti.sum()), events=int(keep.sum()),
                    tt_exposure_s=float(np.diff(cuts, axis=1).sum()))
        times, interval = times[keep], interval[keep]
        with_orbits = []
        try:
            for p in orbits:
                with_orbits.append(fits.open(p, memmap=False))
            bary = Barycenter([h['ORBIT'] for h in with_orbits], reference, events.header,
                              cfg['epoch_tdb_mjd'])
        finally:
            for h in with_orbits:
                h.close()
    xyz = np.empty((len(times), 3))
    xyz_edges = []
    for i, (lo, hi) in enumerate(cuts):
        spline = bary.position(lo, hi)
        use = interval == i
        xyz[use] = spline(times[use])
        xyz_edges.extend(spline([lo, hi]))
    return meta, bary(times, xyz), bary(np.ravel(cuts), np.asarray(xyz_edges)).reshape(-1, 2)


def phase(t, f, d):
    return t * (f + 0.5*d*t)


def fit_spin(t, fr, dr):
    """Find cycle-count aliases with a heterodyned grid, then refine exact power."""
    lower, upper = np.array([fr[0], dr[0]]), np.array([fr[1], dr[1]])
    mid = (lower + upper) / 2
    span = max(1, np.max(np.abs(t)))
    # Coordinates in cycles at the longest absolute baseline.
    unit = np.array([1/span, 2/span**2])
    bounds = np.array([(lower-mid)/unit, (upper-mid)/unit]).T
    xy = np.stack([t*unit[0], t**2*unit[1]/2], axis=-1)
    carrier = np.remainder(phase(t, *mid), 1)
    # The residual phase is slow: sum demodulated phasors in short blocks to
    # screen the search box. No averaging is used in the final objective.
    stride = min(32., .002 / max(1e-12, np.ptp(fr)/2 + span*np.ptp(dr)/2))
    blocks, which = np.unique(np.floor(t/stride).astype(np.int64), return_inverse=True)
    ct = (blocks + .5)*stride
    sub = np.stack([ct*unit[0], ct**2*unit[1]/2], axis=-1)
    q = np.exp(1j*TAU*carrier)
    def compress(z):
        return np.bincount(which, z.real) + 1j*np.bincount(which, z.imag)
    c1, c2 = compress(q), compress(q*q)
    grids = [np.linspace(a,b, max(2, int(np.ceil((b-a)/.075))+1)) for a,b in bounds]
    grid = np.zeros(tuple(map(len, grids)))
    for h, weights in ((1,c1),(2,c2)):
        a = np.exp(1j * TAU * h * np.outer(grids[0], sub[:,0]))
        b = np.exp(1j * TAU * h * np.outer(sub[:,1], grids[1]))
        grid += np.abs((a * weights) @ b)**2
    # Global screen, including boundary maxima. Refine several competing
    # aliases before ranking them on the original photons.
    top = np.argwhere(grid == maximum_filter(grid, size=3, mode='nearest'))
    rank = top[np.argsort(-grid[tuple(top.T)])[:24]]

    def objective(x, exact):
        if exact:
            feat = xy
            z = np.exp(1j * TAU * (carrier + x[0]*feat[:,0] + x[1]*feat[:,1]))
            z1, z2 = z, z*z
        else:
            feat = sub
            z = np.exp(1j * TAU * (x[0]*feat[:,0] + x[1]*feat[:,1]))
            z1, z2 = c1*z, c2*z*z
        a, b = z1.sum(), z2.sum()
        w = (a.conjugate()*z1 + 2*b.conjugate()*z2).imag
        norm = 2/len(t)
        return -norm*(abs(a)**2+abs(b)**2), 2*TAU*norm*(w @ feat)

    options = dict(ftol=1e-13, gtol=1e-7, maxiter=100)
    screen = []
    for i, j in rank:
        approx = minimize(objective, [grids[0][i], grids[1][j]], args=(False,),
                          jac=True, bounds=bounds, method='L-BFGS-B', options=options)
        if not any(np.linalg.norm(approx.x-r.x)<.001 for r in screen):
            screen.append(approx)
    best = None
    for r in sorted(screen, key=lambda r:r.fun)[:8]:
        result = minimize(objective, r.x, args=(True,), jac=True, bounds=bounds,
                          method='L-BFGS-B', options=options)
        if best is None or result.fun < best.fun:
            best = result
    return np.clip(mid + best.x*unit, lower, upper)


def phase_exposure(intervals, f, d, bins):
    """Integrate dt/dphase over the portion of every turn in each bin."""
    output = np.zeros(bins)
    edge = np.arange(bins + 1) / bins
    for a, b in intervals:
        p, q = phase(np.array([a,b]), f, d)
        rate = f + d*a
        def inverse(dp):
            # Invert phase measured from the left endpoint, stably even at d=0.
            return 2*dp / (rate + np.sqrt(rate**2 + 2*d*dp))
        first, last = np.floor([p, q])
        for cycle in {first, last}:
            dp = np.clip((cycle-p)+edge, 0., q-p)
            output += np.diff(inverse(dp))
        turns = int(last - first - 1)
        if turns > 0:
            u, v = first + 1 - p, last - p
            whole = (v-u) * 2 / (np.sqrt(rate**2 + 2*d*u) + np.sqrt(rate**2 + 2*d*v))
            # Within the complete turns, integrate the linear term of dt/dp
            # about each turn midpoint. Its summed slope equals the change
            # in dt/dp across all turns up to midpoint quadrature error.
            # The neglected curvature is O(turns * d**2 / rate**5).
            slope = (-2*d*(v-u) / ((np.sqrt(rate**2+2*d*u) + np.sqrt(rate**2+2*d*v))
                                  * np.sqrt(rate**2+2*d*u) * np.sqrt(rate**2+2*d*v)))
            output += whole/bins + slope * np.diff(0.5*(edge-.5)**2)
    return output.tolist()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('data', 'config', 'out'):
        parser.add_argument('--'+arg, required=True, type=Path)
    args = parser.parse_args()
    cfg = json.loads(args.config.read_text())
    visits = [str(obs) for obs in cfg['visits']]
    audit, selected = audit_products(args.data/'products', visits)
    products = {}
    with solar_system_ephemeris.set(str(args.data/'de421.bsp')):
        for obs in visits:
            sel = selected[obs]
            reduced = [reduce_events(p, list(sel['ORBIT'].values()), obs, cfg)
                       for _, p in sorted(sel['EVENTS'].items())]
            meta, times, intervals = reduced[0]
            if len(reduced) != 1:
                raise ValueError('Expected one distinct event product per supplied visit')
            products[obs] = meta, times, intervals
    f, d = fit_spin(np.concatenate([products[obs][1] for obs in visits]),
                    cfg['frequency_range_hz'], cfg['derivative_range_hz_per_s'])
    bins = cfg['phase_bins']
    phasors = np.zeros(2, complex)
    n = 0
    output = {}
    for obs, (meta, times, intervals) in products.items():
        ph = np.remainder(phase(times, f, d), 1)
        z = np.exp(1j*TAU*ph)
        sums = np.array([z.sum(), (z*z).sum()])
        phasors += sums
        n += len(z)
        h1, h2 = sums/len(z)
        meta.update(tdb_probes_s=times[[0,len(z)//2,-1]].tolist(),
                    mean_h1=[h1.real,h1.imag], mean_h2=[h2.real,h2.imag],
                    phase_counts=np.bincount(np.minimum((ph*bins).astype(int), bins-1),
                                             minlength=bins).tolist(),
                    phase_exposure_tdb_s=phase_exposure(intervals, f, d, bins))
        output[obs] = meta
    result = dict(audit=audit, frequency_hz=float(f), derivative_hz_per_s=float(d),
                  coherent_power=float(2/n*np.sum(np.abs(phasors)**2)), visits=output)
    args.out.write_text(json.dumps(result, allow_nan=False, indent=2)+'\n')


if __name__ == '__main__':
    main()
