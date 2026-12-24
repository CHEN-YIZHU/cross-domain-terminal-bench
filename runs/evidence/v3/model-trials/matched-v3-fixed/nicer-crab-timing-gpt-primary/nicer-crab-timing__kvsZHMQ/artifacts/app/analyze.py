#!/usr/bin/env python3
"""Offline NICER counting/timing reduction (TT -> DE421 barycentric TDB).

No clock, response, deadtime, or absolute pulse-phase calibration is applied.
"""
import argparse
import json
from pathlib import Path
import numpy as np
from scipy.interpolate import CubicSpline
from astropy.io import fits
from astropy.time import Time, TimeDelta
from astropy.coordinates import get_body_barycentric_posvel, get_body_barycentric
from astropy import units as u
from astropy.constants import c, au
from astropy.utils import iers

iers.conf.auto_download = False


def union(intervals):
    """Chronological half-open interval union."""
    result = []
    for a, b in sorted(np.asarray(intervals).reshape(-1, 2).tolist()):
        if b <= a:
            continue
        if result and a <= result[-1][1]:
            result[-1][1] = max(b, result[-1][1])
        else:
            result.append([a, b])
    return np.asarray(result, dtype=np.float64).reshape(-1, 2)


def find_inputs(directory):
    event = orbit = None
    for p in sorted(Path(directory).glob('*')):
        if not (p.name.endswith('.fits') or p.name.endswith('.fits.gz')):
            continue
        with fits.open(p) as hdus:
            if 'EVENTS' in hdus and 'GTI' in hdus:
                event = p
            if 'ORBIT' in hdus:
                orbit = p
    if event is None or orbit is None:
        raise ValueError('Need FITS EVENTS/GTI and ORBIT extensions in --data')
    return event, orbit, next(Path(directory).glob('*.bsp')).resolve()


def barycenter(seconds, header, orbit_file, kernel, epoch):
    """Geocentric TT/TDB conversion + spacecraft Einstein, Roemer, solar Shapiro.

    The solar logarithm uses distance in AU, the conventional pulsar-timing
    additive constant (as in PINT). Orbit coordinates are J2000 inertial metres.
    """
    with fits.open(orbit_file) as h:
        tab, oh = h['ORBIT'].data, h['ORBIT'].header
        ot = np.asarray(tab['TIME'], dtype=float) + oh.get('TIMEZERO', 0.)
        # Align orbit and event mission epochs without subtracting large MJDs.
        ot += ((oh['MJDREFI'] - header['MJDREFI']) +
               (oh['MJDREFF'] - header['MJDREFF'])) * 86400.
        xyz = np.column_stack([tab[k] for k in ('X', 'Y', 'Z')])
        order = np.argsort(ot)
        interp = CubicSpline(ot[order], xyz[order], axis=0)
    sc = interp(seconds).T
    tt = Time(header['MJDREFI'], header['MJDREFF'] + seconds / 86400.,
              format='mjd', scale='tt')
    tdb = tt.tdb
    earth, vel = get_body_barycentric_posvel('earth', tdb, ephemeris=str(kernel))
    einstein = np.sum(sc * vel.xyz.to_value(u.m/u.s), axis=0) / c.value**2
    corrected = tdb + TimeDelta(einstein, format='sec')
    earth, _ = get_body_barycentric_posvel('earth', corrected, ephemeris=str(kernel))
    sun = get_body_barycentric('sun', corrected, ephemeris=str(kernel))
    ra, dec = np.deg2rad([header['RA_OBJ'], header['DEC_OBJ']])
    direction = np.array([np.cos(dec)*np.cos(ra), np.cos(dec)*np.sin(ra), np.sin(dec)])
    observer = earth.xyz.to_value(u.m) + sc
    roemer = direction @ observer / c.value
    to_sun = sun.xyz.to_value(u.m) - observer
    r = np.sqrt(np.sum(to_sun**2, axis=0))
    # IAU nominal solar mass parameter / c^3, the PINT Tsun constant.
    from pint import Tsun
    shapiro = -2 * Tsun.to_value(u.s) * np.log((r - direction @ to_sun) / au.value)
    relative = (corrected - Time(epoch, format='mjd', scale='tdb')).to_value(u.s)
    return np.asarray(relative + roemer - shapiro, dtype=np.float64)


def search(times, grid):
    start, step, number = grid
    frequencies = start + step * np.arange(int(number))
    t = times - times[0]
    power = np.empty(len(frequencies), dtype=np.float64)
    for i, f in enumerate(frequencies):
        z = np.exp((2j*np.pi*f) * t)
        power[i] = 2/len(t) * (abs(z.sum())**2 + abs((z*z).sum())**2)
    best = int(np.argmax(power))
    return power, best, frequencies[best]


def phase_exposure(intervals, frequency, bins):
    """Integrate a periodic bin indicator, including both fractional cycles."""
    if frequency == 0:
        out = np.zeros(bins)
        out[0] = np.sum(np.diff(union(intervals), axis=1))
        return out
    edges = np.arange(bins, dtype=np.longdouble) / bins
    out = np.zeros(bins, dtype=np.longdouble)
    for a, b in union(intervals):
        x, y = np.longdouble(a)*frequency, np.longdouble(b)*frequency
        if y < x:
            x, y = y, x
        nx, ny = np.floor(x), np.floor(y)
        # Primitive of each periodic indicator at x and y.
        out += ((ny-nx)/bins +
                np.clip(y-ny-edges, 0, 1/np.longdouble(bins)) -
                np.clip(x-nx-edges, 0, 1/np.longdouble(bins))) / abs(frequency)
    return np.asarray(out, dtype=np.float64)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', required=True)
    parser.add_argument('--config', required=True)
    parser.add_argument('--out', required=True)
    args = parser.parse_args()
    with open(args.config) as f:
        cfg = json.load(f)
    event, orbit, kernel = find_inputs(args.data)
    with fits.open(event) as h:
        eh = h['EVENTS'].header.copy()
        gh = h['GTI'].header
        times = np.asarray(h['EVENTS'].data['TIME'], dtype=float) + eh.get('TIMEZERO', 0.)
        pi = np.asarray(h['EVENTS'].data['PI'], dtype=int)
        g = np.column_stack([h['GTI'].data[k] for k in ('START', 'STOP')]).astype(float)
        g += gh.get('TIMEZERO', 0.)
    lo, hi = cfg['tt_window']
    g[:, 0] = np.maximum(g[:, 0], lo)
    g[:, 1] = np.minimum(g[:, 1], hi)
    tt_gti = g[g[:, 1] > g[:, 0]]
    tt_gti = tt_gti[np.argsort(tt_gti[:, 0], kind='stable')]
    merged = union(tt_gti)
    idx = np.searchsorted(merged[:, 0], times, side='right') - 1
    valid = (idx >= 0) & (times < merged[np.maximum(idx, 0), 1])
    valid &= (times >= lo) & (times < hi)
    valid &= (pi >= cfg['pi_range'][0]) & (pi < cfg['pi_range'][1])
    rows = np.flatnonzero(valid)
    all_times = np.concatenate((times[rows], tt_gti.ravel()))
    mapped = barycenter(all_times, eh, orbit, kernel, cfg['epoch_tdb_mjd'])
    bary_time = mapped[:len(rows)]
    bary_gti = mapped[len(rows):].reshape(-1, 2)
    power, best, frequency = search(bary_time, cfg['frequency_grid'])
    bins = int(cfg['phase_bins'])
    phase = np.remainder(frequency*bary_time, 1.)
    phase_index = np.floor(phase*bins).astype(int)
    band = np.searchsorted(cfg['band_edges_pi'], pi[rows], side='right') - 1
    nbands = len(cfg['band_edges_pi']) - 1
    counts = np.bincount(band*bins + phase_index, minlength=nbands*bins).reshape(nbands, bins)
    exposure = phase_exposure(bary_gti, frequency, bins)
    np.savez(args.out, rows=rows, tt_gti=tt_gti, bary_time=bary_time,
             bary_gti=bary_gti, power=power, best_index=np.int64(best),
             counts=counts, exposure=exposure)
    print(f'{len(rows)} photons; best grid index {best}, f={frequency:.10g} Hz, '
          f'Z2_2={power[best]:.3f}; barycentric exposure {exposure.sum():.6f} s')


if __name__ == '__main__':
    main()
