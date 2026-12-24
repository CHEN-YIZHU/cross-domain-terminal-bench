"""Offline NICER event timing and phase exposure."""
import argparse
import json
from pathlib import Path

import numpy as np
from astropy import constants as const
from astropy.coordinates import SkyCoord, get_body_barycentric, get_body_barycentric_posvel
from astropy.io import fits
from astropy.time import Time
from scipy.interpolate import CubicSpline


def select(data, config):
    with fits.open(data / 'crab.detector00.fits.gz') as hdus:
        events, gti = hdus['EVENTS'], hdus['GTI']
        header = events.header
        t = events.data['TIME'] + header['TIMEZERO']
        pi = events.data['PI']
        intervals = np.column_stack((gti.data['START'], gti.data['STOP']))
        intervals += gti.header['TIMEZERO']
    intervals = np.clip(intervals, *config['tt_window'])
    intervals = intervals[intervals[:, 0] < intervals[:, 1]]
    intervals = intervals[np.argsort(intervals[:, 0])]
    # The supplied GTIs are disjoint. Match each event to its latest start.
    i = np.searchsorted(intervals[:, 0], t, side='right') - 1
    lo, hi = config['pi_range']
    rows = np.flatnonzero((i >= 0) & (t < intervals[i, 1]) & (pi >= lo) & (pi < hi))
    return header, rows, t[rows], pi[rows], intervals


def barycenter(data, header, mission, epoch):
    with fits.open(data / 'crab.orbit.fits.gz') as hdus:
        orbit = hdus['ORBIT']
        knots = orbit.data['TIME'] + orbit.header['TIMEZERO']
        xyz = np.column_stack([orbit.data[k] for k in 'XYZ'])
    spacecraft = CubicSpline(knots, xyz, extrapolate=False)(mission)
    direction = SkyCoord(header['RA_OBJ'], header['DEC_OBJ'], unit='deg',
                         frame='icrs').cartesian.xyz.value
    # Keep the fractional day separate to retain sub-microsecond precision.
    tt = Time(header['MJDREFI'], header['MJDREFF'] + mission / 86400,
              format='mjd', scale='tt')
    tdb = tt.tdb
    seconds = (tdb - Time(epoch, format='mjd', scale='tdb')).sec
    kernel = str((data / 'de421.bsp').resolve())
    earth, velocity = get_body_barycentric_posvel('earth', tdb, ephemeris=kernel)
    sun = get_body_barycentric('sun', tdb, ephemeris=kernel)
    observer = earth.xyz.to_value('m').T + spacecraft
    c = const.c.value
    seconds += np.sum(spacecraft * velocity.xyz.to_value('m/s').T, axis=1) / c**2
    seconds += observer @ direction / c
    # Subtract the solar propagation delay, with the PINT 1 AU convention.
    to_sun = sun.xyz.to_value('m').T - observer
    distance = np.linalg.norm(to_sun, axis=1) - to_sun @ direction
    seconds += 2 * const.GM_sun.value / c**3 * np.log(distance / const.au.value)
    return seconds


def search(times, grid):
    a, d, n = grid
    frequencies = a + d * np.arange(n)
    centered = times - times[0]
    power = np.empty(n)
    for i, f in enumerate(frequencies):
        z = np.exp((2j * np.pi * f) * centered)
        power[i] = 2 / times.size * (abs(z.sum())**2 + abs((z * z).sum())**2)
    best = np.argmax(power)
    return power, best, frequencies[best]


def phase_exposure(intervals, frequency, bins):
    if frequency == 0:
        result = np.zeros(bins)
        result[0] = np.diff(intervals, axis=1).sum()
        return result
    # Integral of each periodic bin indicator from phase zero to x:
    # complete cycles plus the portion of the current cycle inside the bin.
    x = intervals * frequency
    cycles = np.floor(x)
    left = np.arange(bins) / bins
    partial = np.clip((x - cycles)[..., None] - left, 0, 1 / bins)
    full = (cycles[:, 1] - cycles[:, 0]).sum() / bins
    return (full + (partial[:, 1] - partial[:, 0]).sum(axis=0)) / frequency


def main():
    parser = argparse.ArgumentParser()
    for name in ('data', 'config', 'out'):
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    cfg = json.loads(args.config.read_text())
    header, rows, times, pi, tt_gti = select(args.data, cfg)
    mapped = barycenter(args.data, header, np.r_[times, tt_gti.ravel()], cfg['epoch_tdb_mjd'])
    bary_time = mapped[:len(rows)]
    bary_gti = mapped[len(rows):].reshape(tt_gti.shape)
    power, best_index, f = search(bary_time, cfg['frequency_grid'])
    bins = cfg['phase_bins']
    edges = cfg['band_edges_pi']
    band = np.searchsorted(edges, pi, side='right') - 1
    phase = ((f * bary_time) % 1 * bins).astype(int)
    counts = np.bincount(band * bins + phase, minlength=(len(edges)-1)*bins).reshape(-1, bins)
    exposure = phase_exposure(bary_gti, f, bins)
    np.savez(args.out, rows=rows, tt_gti=tt_gti, bary_time=bary_time, bary_gti=bary_gti,
             power=power, best_index=best_index, counts=counts, exposure=exposure)


if __name__ == '__main__':
    main()
