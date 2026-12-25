#!/usr/bin/env python3
"""Audit NICER products, barycenter the selected photons, and fit their phase."""

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path

import numpy as np
from astropy import units as u
from astropy.constants import GM_sun, au, c
from astropy.coordinates import (
    get_body_barycentric,
    get_body_barycentric_posvel,
    solar_system_ephemeris,
)
from astropy.io import fits
from astropy.time import Time
from scipy.interpolate import CubicSpline
from scipy.ndimage import maximum_filter
from scipy.optimize import minimize


DAY = 86400
TAU = 2 * np.pi
LIGHT_SPEED = c.value
SOLAR_TIME = GM_sun.value / LIGHT_SPEED**3
AU_METRES = au.value


def audit_products(root, visits):
    audit = []
    selected = defaultdict(list)
    identities = {}
    for path in sorted(root.rglob('*')):
        if not path.is_file():
            continue
        with path.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        if digest not in identities:
            with fits.open(path) as hdus:
                ids = {str(hdu.header['OBS_ID']).strip() for hdu in hdus
                       if 'OBS_ID' in hdu.header}
                if len(ids) != 1:
                    raise ValueError(f'Expected one consistent OBS_ID in {path}: {ids}')
                obsid, = ids
                if 'EVENTS' in hdus and 'GTI' in hdus:
                    kind = 'EVENTS'
                    header = hdus[kind].header
                    eligible = (header.get('TIMESYS') == 'TT'
                                and header.get('TIMEREF') == 'LOCAL'
                                and header.get('CLOCKAPP') is True)
                elif 'ORBIT' in hdus:
                    kind = 'ORBIT'
                    eligible = True
                else:
                    raise ValueError(f'Unrecognized FITS product: {path}')
            identities[digest] = (obsid, kind, eligible)
            if obsid in visits and eligible:
                status = 'used'
                selected[obsid, kind].append(path)
            elif obsid in visits:
                raise ValueError(f'Inconsistent event clock metadata in {path}')
            else:
                status = 'unrequested'
        else:
            obsid, kind, eligible = identities[digest]
            status = 'duplicate' if obsid in visits and eligible else 'unrequested'
        audit.append(dict(file=path.relative_to(root).as_posix(), sha256=digest,
                          kind=kind, obsid=obsid, status=status))
    return audit, selected


def mjd_reference(header):
    return np.longdouble(header['MJDREFI']), np.longdouble(header['MJDREFF'])


def time_column(hdu, column, reference):
    day, fraction = mjd_reference(hdu.header)
    shift = ((day - reference[0]) + (fraction - reference[1])) * DAY
    return np.asarray(hdu.data[column], dtype=np.float64) + (
        float(hdu.header.get('TIMEZERO', 0)) + float(shift)
    )


def interval_union(intervals):
    result = []
    for start, stop in sorted(intervals):
        if stop <= start:
            continue
        if result and start <= result[-1][1]:
            result[-1][1] = max(result[-1][1], stop)
        else:
            result.append([start, stop])
    return np.asarray(result, dtype=float).reshape(-1, 2)


def intersect_intervals(left, right):
    result = []
    i = j = 0
    while i < len(left) and j < len(right):
        start = max(left[i, 0], right[j, 0])
        stop = min(left[i, 1], right[j, 1])
        if start < stop:
            result.append((start, stop))
        if left[i, 1] < right[j, 1]:
            i += 1
        else:
            j += 1
    return np.asarray(result, dtype=float).reshape(-1, 2)


def barycenter(seconds, orbit, intervals, reference, direction, epoch):
    """Convert native TT seconds using continuous orbit segments and DE421."""
    orbit_time = time_column(orbit, 'TIME', reference)
    position = np.column_stack([orbit.data[k] for k in ('X', 'Y', 'Z')])
    order = np.argsort(orbit_time, kind='stable')
    orbit_time, position = orbit_time[order], position[order]
    breaks = np.flatnonzero(np.diff(orbit_time) > 120) + 1
    segments = np.split(np.arange(len(orbit_time)), breaks)
    starts = np.array([orbit_time[seg[0]] for seg in segments])
    stops = np.array([orbit_time[seg[-1]] for seg in segments])
    gti_segment = np.searchsorted(starts, intervals[:, 0], side='right') - 1
    if np.any(gti_segment < 0) or np.any(intervals[:, 1] > stops[gti_segment]):
        raise ValueError('Effective GTI crosses unsupported orbit times')
    event_interval = np.searchsorted(intervals[:, 0], seconds, side='right') - 1
    event_segment = gti_segment[event_interval]
    tdb_events = np.empty_like(seconds)
    tdb_intervals = np.empty_like(intervals)
    epoch_day = np.floor(epoch)
    native_origin = ((reference[0] - epoch_day)
                     + (reference[1] - (epoch - epoch_day))) * DAY
    for seg_id in np.unique(gti_segment):
        take_events = np.flatnonzero(event_segment == seg_id)
        take_intervals = np.flatnonzero(gti_segment == seg_id)
        points = np.concatenate((seconds[take_events], intervals[take_intervals].ravel()))
        seg = segments[seg_id]
        anchor = orbit_time[seg[0]]
        spacecraft = CubicSpline(orbit_time[seg] - anchor, position[seg],
                                 extrapolate=False)(points - anchor)

        # The spacecraft orbit needs its native sampling. The smooth geocentric
        # ephemeris and TT-to-TDB correction can be interpolated on a minute grid.
        start, stop = intervals[take_intervals[0], 0], intervals[take_intervals[-1], 1]
        n_grid = max(4, int(np.ceil((stop - start) / 60)) + 1)
        grid = np.linspace(start, stop, n_grid)
        tt = Time(float(reference[0]), float(reference[1]) + grid / DAY,
                  format='mjd', scale='tt')
        tdb = tt.tdb
        earth, velocity = get_body_barycentric_posvel('earth', tdb)
        sun = get_body_barycentric('sun', tdb)
        ephemeris = np.column_stack((
            tt.delta_tdb_tt,
            earth.xyz.to_value(u.m).T,
            velocity.xyz.to_value(u.m / u.s).T,
            (sun.xyz - earth.xyz).to_value(u.m).T,
        ))
        values = CubicSpline(grid - start, ephemeris, extrapolate=False)(points - start)
        geometric = (values[:, 1:4] + spacecraft) @ direction / LIGHT_SPEED
        einstein = values[:, 0] + np.einsum('ij,ij->i', spacecraft, values[:, 4:7]) / LIGHT_SPEED**2
        to_sun = values[:, 7:10] - spacecraft
        shapiro = -2 * SOLAR_TIME * np.log(
            (np.linalg.norm(to_sun, axis=1) - to_sun @ direction) / AU_METRES
        )
        corrected = np.asarray(native_origin + points, dtype=float) + geometric + einstein - shapiro
        count = len(take_events)
        tdb_events[take_events] = corrected[:count]
        tdb_intervals[take_intervals] = corrected[count:].reshape(-1, 2)
    return tdb_events, tdb_intervals


def reduce_visit(event_path, orbit_path, obsid, config):
    with fits.open(event_path) as event_file, fits.open(orbit_path) as orbit_file:
        events = event_file['EVENTS']
        gti = event_file['GTI']
        reference = mjd_reference(events.header)
        intervals = interval_union(zip(time_column(gti, 'START', reference),
                                       time_column(gti, 'STOP', reference)))
        windows = config['tt_windows'][obsid]
        if windows is not None:
            intervals = intersect_intervals(intervals, interval_union(windows))
        times = time_column(events, 'TIME', reference)
        index = np.searchsorted(intervals[:, 0], times, side='right') - 1
        in_gti = (index >= 0) & (times < intervals[index, 1])
        pi_min, pi_max = config['pi_range']
        pi = events.data['PI']
        keep = in_gti & (pi >= pi_min) & (pi < pi_max)
        if config['detector_ids'] is not None:
            keep &= np.isin(events.data['DET_ID'], config['detector_ids'])
        ra, dec = np.deg2rad([events.header['RA_OBJ'], events.header['DEC_OBJ']])
        direction = np.array([np.cos(dec) * np.cos(ra), np.cos(dec) * np.sin(ra), np.sin(dec)])
        tdb, tdb_gti = barycenter(times[keep], orbit_file['ORBIT'], intervals,
                                  reference, direction, np.longdouble(config['epoch_tdb_mjd']))
        counts = dict(rows_before=len(times), rows_in_gti=int(in_gti.sum()), events=len(tdb),
                      tt_exposure_s=float(np.diff(intervals, axis=1).sum()),
                      tdb_probes_s=tdb[[0, len(tdb)//2, -1]].tolist())
    return tdb, tdb_gti, counts


def sum_complex_by_group(groups, values):
    return np.bincount(groups, weights=values.real) + 1j * np.bincount(groups, weights=values.imag)


def spin_fit(times, config):
    """Search both parameter bounds and refine the coherent maxima."""
    scale = max(np.max(np.abs(times)), 1.)
    t = times / scale
    t2 = t*t
    parameter_scale = np.array([scale, .5*scale**2])
    limits = np.array([config['frequency_range_hz'], config['derivative_range_hz_per_s']])
    middle = limits.mean(axis=1)
    bounds = (limits - middle[:, None]) * parameter_scale[:, None]
    base_phase = middle[0]*times + .5*middle[1]*times**2
    first = np.exp(1j * TAU * np.remainder(base_phase, 1.))
    baselines = (first, first**2)

    # Near the center of each occupied 32 s block, the offset from the
    # trial spin phase is bounded by a small fraction of a radian. Use the
    # zeroth moment on the grid and three orders of within-block phase for
    # refining its peaks. Re-evaluate the winning peak on individual photons.
    half_block = 16.
    block, groups = np.unique(np.floor(times / (2*half_block)), return_inverse=True)
    centers_s = (2*block + 1)*half_block
    s = half_block / scale
    centers = centers_s / scale
    centers2 = centers**2
    offset = (times - centers_s[groups]) / half_block
    moments = np.array([[sum_complex_by_group(groups, base * offset**i) for i in range(6)]
                        for base in baselines])
    x_grid, y_grid = (np.linspace(lo, hi, 1 + int(np.ceil((hi-lo)*14))) for lo, hi in bounds)
    grid_power = np.zeros((len(x_grid), len(y_grid)))
    for h, coeff in enumerate(moments[:, 0], 1):
        left = np.exp(1j*TAU*h*np.outer(x_grid, centers)) * coeff
        right = np.exp(1j*TAU*h*np.outer(centers2, y_grid))
        grid_power += np.abs(left @ right)**2
    peaks = np.argwhere(grid_power == maximum_filter(grid_power, size=3))
    scores = grid_power[peaks[:, 0], peaks[:, 1]]
    starts = peaks[np.argsort(scores)[-32:][::-1]]

    def objective(parameters, exact=False):
        x, y = parameters
        power = 0.
        gradient = np.zeros(2)
        for h in (1, 2):
            k = TAU*h
            if exact:
                phasors = baselines[h-1] * np.exp(1j*k*(x*t + y*t2))
                a = phasors.sum()
                dx = np.sum(phasors*t)
                dy = np.sum(phasors*t2)
            else:
                weights = np.exp(1j*k*(x*centers + y*centers2))
                linear = k*s*(x + 2*y*centers)
                quadratic = k*s*s*y
                expansion = np.array([np.ones_like(linear), 1j*linear,
                                      1j*quadratic - .5*linear**2,
                                      -linear*quadratic - (1j/6)*linear**3])
                m = moments[h-1]
                sums = [np.sum(expansion * m[i:i+4], axis=0) for i in range(3)]
                a = np.sum(weights*sums[0])
                dx = np.sum(weights*(centers*sums[0] + s*sums[1]))
                dy = np.sum(weights*(centers2*sums[0] + 2*s*centers*sums[1] + s*s*sums[2]))
            power += abs(a)**2
            gradient += 2*np.real(1j*k*np.conj(a)*np.array([dx, dy]))
        factor = -2/len(times)
        return factor*power, factor*gradient

    def refine(start, exact):
        return minimize(objective, start, args=(exact,), jac=True, bounds=bounds,
                        method='L-BFGS-B', options={'ftol': 1e-13, 'gtol': 1e-8})

    best = min((refine([x_grid[i], y_grid[j]], False) for i, j in starts),
               key=lambda result: result.fun)
    best = refine(best.x, True)
    return np.clip(middle + best.x / parameter_scale, limits[:, 0], limits[:, 1])


def phase(time, frequency, derivative):
    return frequency*time + .5*derivative*time*time


def phase_exposure(intervals, frequency, derivative, bins):
    result = np.zeros(bins)
    edges = np.linspace(0., 1., bins+1)
    midpoints = (edges[:-1] + edges[1:])/2
    for start, stop in intervals:
        start_phase = phase(start, frequency, derivative)
        stop_phase = phase(stop, frequency, derivative)
        start_cycle, stop_cycle = np.floor([start_phase, stop_phase])
        initial_frequency = frequency + derivative*start

        def local_frequency(p):
            return np.sqrt(initial_frequency**2 + 2*derivative*(p - start_phase))

        def add_fragment(cycle, low, high):
            left = np.maximum(edges[:-1], low)
            right = np.maximum(left, np.minimum(edges[1:], high))
            # Rationalized difference of the two inverse-phase roots.
            result[:] += 2*(right-left) / (local_frequency(cycle + left)
                                          + local_frequency(cycle + right))

        if start_cycle == stop_cycle:
            add_fragment(start_cycle, start_phase-start_cycle, stop_phase-stop_cycle)
            continue
        add_fragment(start_cycle, start_phase-start_cycle, 1.)
        add_fragment(stop_cycle, 0., stop_phase-stop_cycle)
        complete_cycles = int(stop_cycle-start_cycle) - 1
        if complete_cycles:
            # Average dt/dphase at the center of the full set of same-bin
            # fragments. Subdivide if the second-derivative error bound calls
            # for it. For the Crab data this error is below 1e-9 s per GTI.
            curvature = 3*derivative**2 / min(initial_frequency, frequency+derivative*stop)**5
            if curvature:
                max_span = max(1, int(np.sqrt(8e-10*bins/(complete_cycles*curvature))))
            else:
                max_span = complete_cycles
            for offset in range(0, complete_cycles, max_span):
                count = min(max_span, complete_cycles-offset)
                mean_phase = start_cycle + 1 + offset + (count-1)/2 + midpoints
                result += (count/bins) / local_frequency(mean_phase)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', type=Path, required=True)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.config.read_text())
    visits = sorted(config['visits'])
    audit, products = audit_products(args.data / 'products', set(visits))
    reduced = {}
    with solar_system_ephemeris.set(str((args.data / 'de421.bsp').resolve())):
        for obsid in visits:
            event_path, = products[obsid, 'EVENTS']
            orbit_path, = products[obsid, 'ORBIT']
            reduced[obsid] = reduce_visit(event_path, orbit_path, obsid, config)
    times = np.concatenate([reduced[obsid][0] for obsid in visits])
    frequency, derivative = spin_fit(times, config)
    bins = int(config['phase_bins'])
    summaries = {}
    pooled = np.zeros(2, dtype=complex)
    for obsid, (tdb, intervals, summary) in reduced.items():
        frac = np.remainder(phase(tdb, frequency, derivative), 1.)
        z = np.exp(1j*TAU*frac)
        harmonics = np.array([z.sum(), (z*z).sum()])
        pooled += harmonics
        for h, mean in enumerate(harmonics/len(tdb), 1):
            summary[f'mean_h{h}'] = [float(mean.real), float(mean.imag)]
        indices = np.minimum((frac*bins).astype(int), bins-1)
        summary['phase_counts'] = np.bincount(indices, minlength=bins).tolist()
        summary['phase_exposure_tdb_s'] = phase_exposure(intervals, frequency, derivative, bins).tolist()
        summaries[obsid] = summary
    result = dict(audit=audit, frequency_hz=float(frequency), derivative_hz_per_s=float(derivative),
                  coherent_power=float(2*np.sum(np.abs(pooled)**2)/len(times)), visits=summaries)
    args.out.write_text(json.dumps(result, allow_nan=False, indent=2) + '\n')


if __name__ == '__main__':
    main()
