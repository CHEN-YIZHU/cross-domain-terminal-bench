#!/usr/bin/env python3
"""Offline NICER counting/timing reduction (TT mission times -> barycentric TDB).

No response, livetime, clock-file, or absolute pulse-phase calibration is applied.
"""
import argparse
import json
from pathlib import Path

import numpy as np
from scipy.interpolate import CubicSpline
from astropy.io import fits
from astropy.time import Time, TimeDelta
from astropy.coordinates import EarthLocation, get_body_barycentric_posvel, solar_system_ephemeris
from astropy import units as u
from astropy.constants import c, au
from astropy.utils import iers

# Never ask IERS or an ephemeris service for network data.
iers.conf.auto_download = False


def union_intervals(intervals):
    """Sorted union of nonempty half-open intervals."""
    result = []
    for a, b in sorted(np.asarray(intervals).reshape(-1, 2).tolist()):
        if b <= a:
            continue
        if result and a <= result[-1][1]:
            result[-1][1] = max(b, result[-1][1])
        else:
            result.append([a, b])
    return np.asarray(result, dtype=np.float64).reshape(-1, 2)


def read_selection(event_file, config):
    with fits.open(event_file) as hdus:
        h = hdus['EVENTS'].header.copy()
        events = hdus['EVENTS'].data
        times = np.asarray(events['TIME'], dtype=np.float64) + h.get('TIMEZERO', 0.)
        pi = np.asarray(events['PI']).copy()
        gh = hdus['GTI'].header
        g = hdus['GTI'].data
        gtis = np.column_stack((g['START'], g['STOP'])).astype(np.float64)
        gtis += gh.get('TIMEZERO', 0.)
    # The supplied extensions share a TT epoch. Express any GTI epoch offset
    # in the event extension's native mission seconds as well.
    offset = ((gh.get('MJDREFI', h['MJDREFI']) - h['MJDREFI']) +
              (gh.get('MJDREFF', h['MJDREFF']) - h['MJDREFF'])) * 86400.
    gtis += offset
    lo, hi = config['tt_window']
    gtis[:, 0] = np.maximum(gtis[:, 0], lo)
    gtis[:, 1] = np.minimum(gtis[:, 1], hi)
    gtis = gtis[gtis[:, 1] > gtis[:, 0]]
    gtis = gtis[np.argsort(gtis[:, 0], kind='stable')]
    merged = union_intervals(gtis)
    idx = np.searchsorted(merged[:, 0], times, side='right') - 1
    in_gti = (idx >= 0) & (times < merged[np.maximum(idx, 0), 1])
    p0, p1 = config['pi_range']
    rows = np.flatnonzero(in_gti & (times >= lo) & (times < hi) & (pi >= p0) & (pi < p1))
    return h, rows, times[rows], pi[rows], gtis


def barycenter(times, header, orbit_file, kernel, epoch):
    """PINT-equivalent infinite-distance geometric + solar Shapiro model.

    TT(TAI) to geocentric TDB uses ERFA; add r_sc dot v_earth / c^2.
    The solar Shapiro convention uses AU inside the logarithm, as in PINT.
    Cubic not-a-knot interpolation uses native mission seconds, including
    all supplied orbit samples; no evaluation is needed in the orbit gap.
    """
    with fits.open(orbit_file) as hdus:
        oh = hdus['ORBIT'].header
        orbit = hdus['ORBIT'].data
        ot = np.asarray(orbit['TIME'], dtype=float) + oh.get('TIMEZERO', 0.)
        ot += ((oh['MJDREFI'] - header['MJDREFI']) +
               (oh['MJDREFF'] - header['MJDREFF'])) * 86400.
        xyz = np.column_stack([orbit[k] for k in ('X', 'Y', 'Z')]).astype(float)
    order = np.argsort(ot)
    ot, xyz = ot[order], xyz[order]
    unique = np.r_[np.diff(ot) > 0, True]
    interp = CubicSpline(ot[unique], xyz[unique], axis=0, extrapolate=False)
    sc = interp(times).T
    if not np.all(np.isfinite(sc)):
        raise ValueError('Requested time outside orbit coverage')
    geocenter = EarthLocation.from_geocentric(0., 0., 0., unit=u.m)
    tt = Time(header['MJDREFI'], header['MJDREFF'] + times / 86400.,
              format='mjd', scale='tt', location=geocenter)
    ra, dec = np.deg2rad([header['RA_OBJ'], header['DEC_OBJ']])
    direction = np.array([np.cos(dec)*np.cos(ra), np.cos(dec)*np.sin(ra), np.sin(dec)])
    speed = c.value
    with solar_system_ephemeris.set(str(Path(kernel).resolve())):
        earth, velocity = get_body_barycentric_posvel('earth', tt)
        rel = np.sum(sc * velocity.xyz.to_value(u.m/u.s), axis=0) / speed**2
        tdb = tt.tdb + TimeDelta(rel, format='sec')
        earth, _ = get_body_barycentric_posvel('earth', tdb)
        sun, _ = get_body_barycentric_posvel('sun', tdb)
        # Evaluate spacecraft position at the same corrected time as PINT.
        sc = interp(times + rel).T
        observer = earth.xyz.to_value(u.m) + sc
        to_sun = sun.xyz.to_value(u.m) - observer
        geometric = direction @ observer / speed
        # IAU nominal solar GM / c^3 (PINT Tsun).
        tsun = 4.9254909476412675e-6
        shapiro = -2. * tsun * np.log((np.linalg.norm(to_sun, axis=0) - direction @ to_sun) / au.value)
    seconds = (tdb - Time(epoch, format='mjd', scale='tdb')).to_value(u.s)
    return np.asarray(seconds + geometric - shapiro, dtype=np.float64)


def search(times, grid):
    a, d, n = grid
    frequencies = float(a) + float(d) * np.arange(int(n))
    centered = times - times[0]
    power = np.empty(len(frequencies), dtype=np.float64)
    for i, f in enumerate(frequencies):
        phi = (2. * np.pi * f) * centered
        z1 = np.exp(1j * phi).sum()
        z2 = np.exp(2j * phi).sum()
        power[i] = 2. / len(times) * (abs(z1)**2 + abs(z2)**2)
    best = int(np.argmax(power))
    return power, best, frequencies[best]


def phase_exposure(gtis, frequency, bins):
    """Integrate the periodic bin indicator analytically over the GTI union."""
    exposure = np.zeros(bins, dtype=np.longdouble)
    f = np.longdouble(frequency)
    left = np.arange(bins, dtype=np.longdouble) / bins
    width = np.longdouble(1) / bins
    if f == 0:
        exposure[0] = np.sum(np.diff(union_intervals(gtis), axis=1))
        return exposure.astype(float)
    for a, b in union_intervals(gtis):
        x, y = sorted((np.longdouble(a)*f, np.longdouble(b)*f))
        nx, ny = np.floor(x), np.floor(y)
        # Primitive: floor(x)/bins + clip(frac(x)-bin_left, 0, 1/bins).
        cycles = (ny - nx) * width
        partial = np.clip(y-ny-left, 0, width) - np.clip(x-nx-left, 0, width)
        exposure += (cycles + partial) / abs(f)
    return exposure.astype(np.float64)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', type=Path, required=True)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    with args.config.open() as stream:
        config = json.load(stream)
    h, rows, tt, pi, tt_gti = read_selection(args.data/'crab.detector00.fits.gz', config)
    all_tt = np.concatenate((tt, tt_gti.ravel()))
    mapped = barycenter(all_tt, h, args.data/'crab.orbit.fits.gz',
                        args.data/'de421.bsp', config['epoch_tdb_mjd'])
    bary_time = mapped[:len(tt)]
    bary_gti = mapped[len(tt):].reshape(-1, 2)
    power, best, frequency = search(bary_time, config['frequency_grid'])
    bins = int(config['phase_bins'])
    phases = np.remainder(bary_time * frequency, 1.)
    phase_index = np.minimum((phases*bins).astype(int), bins-1)
    edges = np.asarray(config['band_edges_pi'])
    band = np.searchsorted(edges, pi, side='right') - 1
    counts = np.zeros((len(edges)-1, bins), dtype=np.int64)
    np.add.at(counts, (band, phase_index), 1)
    exposure = phase_exposure(bary_gti, frequency, bins)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    np.savez(args.out, rows=rows, tt_gti=tt_gti, bary_time=bary_time,
             bary_gti=bary_gti, power=power, best_index=np.array(best),
             counts=counts, exposure=exposure)
    print(f'{len(rows)} photons; {len(tt_gti)} GTIs; best grid index {best}, '
          f'f={frequency:.10g} Hz, Z2_2={power[best]:.3f}; '
          f'exposure={exposure.sum():.6f} barycentric s')


if __name__ == '__main__':
    main()
