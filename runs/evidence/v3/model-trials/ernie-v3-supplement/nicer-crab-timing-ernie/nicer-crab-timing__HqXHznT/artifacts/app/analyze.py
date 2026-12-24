#!/usr/bin/env python3
"""Offline NICER photon timing and phase-fold reduction.

The event and GTI columns are interpreted as TT mission seconds.  No clock
corrections, spectral response, or photon-count-based exposure estimate are
applied.  Only analyze.py is needed by this program; FITS products, DE421,
and an optional observation.json are read from --data.
"""

import argparse
import glob
import json
import math
import os

# Use a local ephemeris even when this script is run in another directory.
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import numpy as np
from astropy.io import fits
from scipy.interpolate import CubicSpline
from scipy.interpolate import make_interp_spline

C_M_S = 299792458.0
GM_SUN_S = 4.925490947641266978231e-6  # seconds (DE-compatible TDB units)


def scalar_number(value):
    value = float(np.asarray(value))
    if not np.isfinite(value):
        raise ValueError("Non-finite scalar in configuration")
    return value


def half_open(times, lo, hi):
    return (times >= lo) & (times < hi)


def find_named_hdu(hdul, name, table=False):
    for hdu in hdul:
        if str(hdu.name).strip().upper() == name.upper():
            if not table or isinstance(hdu, (fits.BinTableHDU, fits.TableHDU)):
                return hdu
    raise KeyError("FITS extension %s not found" % name)


def native_seconds(hdu, column):
    """Read mission seconds, preserving the column's TIMEZERO offset."""
    return np.asarray(hdu.data[column], dtype=np.longdouble) + np.longdouble(
        hdu.header.get("TIMEZERO", 0.0)
    )


def time_reference(hdu):
    return scalar_number(hdu.header["MJDREFI"]) + scalar_number(
        hdu.header.get("MJDREFF", 0.0)
    )


def time_from_mission(tt_seconds, reference, scale="tt"):
    """Construct an Astropy Time without losing fractional-second precision."""
    from astropy.time import Time

    # The mission offset is small enough for a separate floating-point offset,
    # while keeping the two MJD components supplied by the FITS header.
    # np.longdouble retains the reference's fractional day when Astropy
    # constructs its two-part Julian date.  A binary float here would round
    # the small MJDREFF to the nearest 40-microsecond double-precision tick.
    reference_ld = np.longdouble(reference)
    reference_i = np.floor(reference_ld)
    return Time(
        np.longdouble(2400000.5) + reference_i,
        (reference_ld - reference_i)
        + np.asarray(tt_seconds, dtype=np.longdouble) / np.longdouble(86400.0),
        format="jd",
        scale=scale,
    )


def bisect_interval(times, edges):
    """Assign values to consecutive half-open intervals using searchsorted."""
    return np.clip(np.searchsorted(edges, times, side="right") - 1, 0, len(edges) - 2)


class BarycentricConverter:
    """Geometric + relativistic and solar-Shapiro TT-to-TDB correction.

    The spacecraft state is cubic interpolation in mission TT.  PINT's solar
    system ephemeris functions supply the Earth and Sun states.  The Shapiro
    formula and geometric correction deliberately use exactly the model stated
    for this analysis (not PINT's model-object defaults).
    """

    def __init__(self, events, gti, data_dir, reference):
        self.events_hdu = events
        self.gti_hdu = gti
        self.reference = reference
        self.kernel = self._find_kernel(data_dir)
        self._load_kernel(self.kernel)

        orbit_hdu = find_named_hdu(fits.open(self._find_orbit(data_dir)), "ORBIT", table=True)
        self.orbit_times = native_seconds(orbit_hdu, "TIME")
        self.orbit_xyz_m = np.column_stack(
            [np.asarray(orbit_hdu.data[k], dtype=np.float64) for k in ("X", "Y", "Z")]
        )
        order = np.argsort(self.orbit_times, kind="stable")
        self.orbit_times = self.orbit_times[order]
        self.orbit_xyz_m = self.orbit_xyz_m[order]
        good = np.r_[True, np.diff(self.orbit_times) > 0]
        self.orbit_times = self.orbit_times[good]
        self.orbit_xyz_m = self.orbit_xyz_m[good]
        if len(self.orbit_times) < 4:
            raise ValueError("The ORBIT extension must contain at least four samples")
        self.orbit_spline = make_interp_spline(
            self.orbit_times, self.orbit_xyz_m, k=3, axis=0, bc_type="not-a-knot"
        )

        events_ref = time_reference(events)
        orbit_ref = time_reference(orbit_hdu)
        gti_ref = time_reference(gti)
        if not np.allclose(
            (events_ref, orbit_ref, gti_ref), (reference,) * 3, rtol=0.0, atol=1e-12
        ):
            raise ValueError("EVENTS, GTI and ORBIT must share the TT reference epoch")

        header = events.header
        if str(header.get("TIMESYS", "TT")).strip().upper() != "TT":
            raise ValueError("EVENTS TIMESYS must be TT")
        self.ra = scalar_number(header["RA_OBJ"])
        self.dec = scalar_number(header["DEC_OBJ"])
        self.direction = np.array(
            [
                math.cos(math.radians(self.dec)) * math.cos(math.radians(self.ra)),
                math.cos(math.radians(self.dec)) * math.sin(math.radians(self.ra)),
                math.sin(math.radians(self.dec)),
            ],
            dtype=np.float64,
        )

    @staticmethod
    def _find_orbit(data_dir):
        candidates = sorted(glob.glob(os.path.join(data_dir, "*")))
        candidates += sorted(glob.glob(os.path.join(data_dir, "*", "*")))
        for candidate in candidates:
            if not os.path.isfile(candidate):
                continue
            try:
                with fits.open(candidate) as hdul:
                    if any(str(h.name).strip().upper() == "ORBIT" for h in hdul):
                        return candidate
            except (OSError, ValueError):
                pass
        raise FileNotFoundError("No FITS file containing an ORBIT extension in %s" % data_dir)

    @staticmethod
    def _find_kernel(data_dir):
        candidates = sorted(glob.glob(os.path.join(data_dir, "de421.bsp")))
        candidates += sorted(glob.glob(os.path.join(data_dir, "*", "de421.bsp")))
        candidates += sorted(glob.glob(os.path.join(data_dir, "**", "de421.bsp"), recursive=True))
        if candidates:
            return candidates[0]
        # PINT's runtime kernel is a useful fallback for another data layout.
        try:
            import pint.config

            candidate = pint.config.runtimefile("de421.bsp")
            if os.path.exists(candidate):
                return candidate
        except Exception:
            pass
        raise FileNotFoundError("de421.bsp was not found in %s" % data_dir)

    @staticmethod
    def _load_kernel(kernel):
        from astropy.coordinates import solar_system_ephemeris

        solar_system_ephemeris.set(kernel)

    def times(self, mission_seconds):
        return time_from_mission(np.asarray(mission_seconds, dtype=np.longdouble), self.reference)

    def _ssb_states(self, times):
        """Return ICRS SSB Earth and Sun positions/velocities in SI units."""
        from pint.solar_system_ephemerides import objPosVel_wrt_SSB

        earth = objPosVel_wrt_SSB("earth", times, "de421", path=self.kernel)
        sun = objPosVel_wrt_SSB("sun", times, "de421", path=self.kernel)
        earth_pos = np.asarray(earth.pos.to_value("m")).T
        earth_vel = np.asarray(earth.vel.to_value("m/s")).T
        sun_pos = np.asarray(sun.pos.to_value("m")).T
        return earth_pos, earth_vel, sun_pos

    def correct(self, mission_seconds):
        mission_seconds = np.asarray(mission_seconds, dtype=np.longdouble)
        # Interpolate in mission TT, separately on each side of the orbit gap.
        spacecraft = self.orbit_spline(mission_seconds).astype(np.float64)
        tt = self.times(mission_seconds)
        tdb_jd = (
            np.asarray(tt.tdb.jd1, dtype=np.longdouble)
            + np.asarray(tt.tdb.jd2, dtype=np.longdouble)
        )
        reference_jd = np.longdouble(2400000.5) + np.longdouble(self.reference)
        # Subtracting before conversion to float retains sub-microsecond TT/TDB
        # information that would be lost in a full Julian-date float.
        tdb_seconds = np.asarray(tdb_jd - reference_jd, dtype=np.float64) * 86400.0

        # PINT/DE421 positions use TDB; construct a precise absolute time for
        # the ephemeris only after retaining the mission-relative offset above.
        from astropy.time import Time

        jd1 = np.asarray(tt.tdb.jd1, dtype=np.float64)
        jd2 = np.asarray(tt.tdb.jd2, dtype=np.float64)
        tdb_time = Time(jd1, jd2, format="jd", scale="tdb")
        earth_ssb, earth_velocity, sun_ssb = self._ssb_states(tdb_time)
        obs_ssb = earth_ssb + spacecraft
        observer_to_sun = sun_ssb - obs_ssb

        geometric = -np.sum(obs_ssb * self.direction, axis=1) / C_M_S
        # First-order observatory velocity correction r_obs . v_Earth/c^2.
        relativistic = np.sum(spacecraft * earth_velocity, axis=1) / (C_M_S * C_M_S)

        # Solar Shapiro delay, with the observer-Sun vector and source direction.
        sun_distance = np.linalg.norm(observer_to_sun, axis=1)
        dot_sun = np.sum(observer_to_sun * self.direction, axis=1)
        log_argument = (sun_distance - dot_sun) / 149597870700.0
        if np.any(log_argument <= 0.0):
            raise ValueError("Invalid observer-Sun-source geometry")
        shapiro = -2.0 * GM_SUN_S * np.log(log_argument)
        return tdb_seconds + geometric + relativistic + shapiro

    def convert_events_and_gti(self, rows, tt_gti):
        event_times = native_seconds(self.events_hdu, "TIME")[rows]
        gti_endpoints = np.asarray(tt_gti, dtype=np.float64).reshape(-1)
        mission = np.concatenate((event_times, gti_endpoints))
        corrected = self.correct(mission)
        n = len(event_times)
        return corrected[:n], corrected[n:].reshape(tt_gti.shape)


def phase_exposure(bary_gti, frequency, epoch_seconds, phase_bins):
    """Integrate the phase-bin indicator over mapped barycentric GTIs.

    Phase is linear in barycentric time between each pair of mapped GTI
    endpoints.  Splitting at all phase-bin boundaries gives an exact result
    for complete cycles, partial endpoint bins, and wraps.  At zero frequency
    the phase is constant and the full duration belongs to one bin.
    """
    phase_bins = int(phase_bins)
    exposure = np.zeros(phase_bins, dtype=np.float64)
    if phase_bins <= 0:
        raise ValueError("phase_bins must be positive")
    if not np.isfinite(frequency) or frequency < 0.0:
        raise ValueError("Frequency must be finite and nonnegative")

    for start, stop in np.asarray(bary_gti, dtype=np.float64):
        duration = float(stop - start)
        if duration <= 0.0:
            continue
        phase_start = (frequency * (start - epoch_seconds)) % 1.0
        phase_stop = phase_start + frequency * duration
        if phase_stop == phase_start:
            index = min(int(math.floor(phase_start * phase_bins)), phase_bins - 1)
            exposure[index] += duration
            continue

        # Boundaries where the linear phase enters a new bin.  The upper
        # endpoint is included as a zero-width boundary; np.diff then produces
        # precisely the half-open bin durations.
        k0 = int(math.floor(phase_start * phase_bins)) + 1
        k1 = int(math.floor(phase_stop * phase_bins))
        if k1 >= k0:
            boundaries = np.arange(k0, k1 + 1, dtype=np.float64) / phase_bins
            times = start + (boundaries - phase_start) / frequency
            edges = np.concatenate(([start], times, [stop]))
            values = np.minimum(
                (np.floor(edges * phase_bins)).astype(np.int64), phase_bins - 1
            )
            exposure += np.bincount(
                values[:-1], weights=np.diff(edges), minlength=phase_bins
            )
        else:
            index = min(int(math.floor(phase_start * phase_bins)), phase_bins - 1)
            exposure[index] += duration
    return exposure


def run(data_dir, config_path, output_path):
    with open(config_path, "r", encoding="utf-8") as stream:
        config = json.load(stream)

    pi_range = [float(x) for x in config["pi_range"]]
    band_edges = [float(x) for x in config["band_edges_pi"]]
    if len(pi_range) != 2 or not pi_range[0] < pi_range[1]:
        raise ValueError("pi_range must be an increasing half-open interval")
    if len(band_edges) < 2 or any(a >= b for a, b in zip(band_edges[:-1], band_edges[1:])):
        raise ValueError("band_edges_pi must be strictly increasing")
    if band_edges[0] > pi_range[0] or band_edges[-1] < pi_range[1]:
        raise ValueError("PI bands must cover pi_range")
    window = [scalar_number(x) for x in config["tt_window"]]
    if len(window) != 2 or window[0] >= window[1]:
        raise ValueError("tt_window must be a nonempty interval")

    event_path = os.path.join(data_dir, "crab.detector00.fits.gz")
    with fits.open(event_path, memmap=False) as hdul:
        events = find_named_hdu(hdul, "EVENTS", table=True)
        gti = find_named_hdu(hdul, "GTI", table=True)
        event_tt_all = native_seconds(events, "TIME")
        event_pi_all = np.asarray(events.data["PI"])
        gti_all = np.column_stack(
            [native_seconds(gti, "START"), native_seconds(gti, "STOP")]
        )
        order = np.argsort(gti_all[:, 0], kind="stable")
        gti_all = gti_all[order]
        lo = max(window[0], float(np.min(gti_all[:, 0]))) if len(gti_all) else window[0]
        hi = min(window[1], float(np.max(gti_all[:, 1]))) if len(gti_all) else window[1]
        clipped = gti_all[
            (gti_all[:, 1] > max(window[0], float(np.min(gti_all[:, 0]))))
            & (gti_all[:, 0] < min(window[1], float(np.max(gti_all[:, 1]))))
        ].copy()
        clipped[:, 0] = np.maximum(clipped[:, 0], window[0])
        clipped[:, 1] = np.minimum(clipped[:, 1], window[1])
        clipped = clipped[clipped[:, 1] > clipped[:, 0]]
        if len(clipped) == 0:
            raise ValueError("The configuration selects no GTI")

        rows = np.flatnonzero(
            half_open(event_tt_all, window[0], window[1])
            & (event_pi_all >= pi_range[0])
            & (event_pi_all < pi_range[1])
        ).astype(np.int64, copy=False)
        # Row selection does not require photons to be within a GTI: the input
        # contract supplies GTIs and a separate observing window.
        if len(rows) == 0:
            raise ValueError("The configuration selects no events")

        reference = time_reference(events)
        converter = BarycentricConverter(events, gti, data_dir, reference)
        bary_time, bary_gti = converter.convert_events_and_gti(rows, clipped)

    # Native GTI rows are already chronological; bary_time and bary_gti retain it.
    bary_gti = np.asarray(bary_gti, dtype=np.float64)

    frequency_grid = config["frequency_grid"]
    if len(frequency_grid) != 3:
        raise ValueError("frequency_grid must be [start, step, count]")
    f0, df, count = scalar_number(frequency_grid[0]), scalar_number(frequency_grid[1]), frequency_grid[2]
    if int(count) != count or int(count) <= 0:
        raise ValueError("frequency grid count must be a positive integer")
    count = int(count)
    frequencies = f0 + np.arange(count, dtype=np.float64) * df

    # Subtracting the common mean is harmless for the statistic and avoids
    # taking trigonometric functions of huge absolute phases.
    t0 = float(np.mean(bary_time)) if len(bary_time) else 0.0
    relative_t = bary_time - t0
    # Direct evaluation is deterministic and gives the first maximum on ties.
    angles1 = (2.0 * np.pi) * relative_t[:, None] * frequencies[None, :]
    angles2 = 2.0 * angles1
    z1 = np.exp(1j * angles1).sum(axis=0)
    z2 = np.exp(1j * angles2).sum(axis=0)
    power = (2.0 / len(bary_time)) * (np.abs(z1) ** 2 + np.abs(z2) ** 2)
    best_index = int(np.argmax(power))

    best_frequency = float(frequencies[best_index])
    epoch_tdb_mjd = scalar_number(config["epoch_tdb_mjd"])
    # bary_time from the converter is seconds from the FITS TT reference.
    # Convert that reference to TDB and form the offset to the requested
    # absolute TDB epoch.  Output and phase calculations use the latter origin.
    reference_time = time_from_mission(np.array([0.0], dtype=np.longdouble), reference)
    reference_tdb_jd = (
        np.asarray(reference_time.tdb.jd1, dtype=np.longdouble)[0]
        + np.asarray(reference_time.tdb.jd2, dtype=np.longdouble)[0]
    )
    reference_jd = np.longdouble(2400000.5) + np.longdouble(reference)
    reference_tdb_offset = float(reference_tdb_jd - reference_jd) * 86400.0
    epoch_offset_from_reference = (
        float(np.longdouble(epoch_tdb_mjd) - np.longdouble(reference)) * 86400.0
        - reference_tdb_offset
    )
    bary_time = np.asarray(bary_time, dtype=np.float64) - epoch_offset_from_reference
    bary_gti = np.asarray(bary_gti, dtype=np.float64) - epoch_offset_from_reference
    epoch_seconds = 0.0  # both bary_time and bary_gti now use the requested epoch

    phase = (best_frequency * (bary_time - epoch_seconds)) % 1.0
    phase_index = np.minimum((phase * int(config["phase_bins"])).astype(np.int64), int(config["phase_bins"]) - 1)
    selected_pi = event_pi_all[rows]
    counts = np.zeros((len(band_edges) - 1, int(config["phase_bins"])), dtype=np.int64)
    # PI edges are converted to eV only to establish their ordering; counting
    # uses the nominal 10 eV/channel convention and half-open bands.
    for band in range(len(band_edges) - 1):
        in_band = (selected_pi >= band_edges[band]) & (selected_pi < band_edges[band + 1])
        counts[band] = np.bincount(phase_index[in_band], minlength=int(config["phase_bins"]))

    exposure = phase_exposure(bary_gti, best_frequency, epoch_seconds, int(config["phase_bins"]))
    arrays = {
        "rows": np.asarray(rows, dtype=np.int64),
        "tt_gti": np.asarray(clipped, dtype=np.float64),
        "bary_time": np.asarray(bary_time, dtype=np.float64),
        "bary_gti": np.asarray(bary_gti, dtype=np.float64),
        "power": np.asarray(power, dtype=np.float64),
        "best_index": np.asarray(best_index, dtype=np.int64),
        "counts": counts,
        "exposure": np.asarray(exposure, dtype=np.float64),
    }
    np.savez(output_path, **arrays)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", required=True, help="Directory containing the supplied FITS files")
    parser.add_argument("--config", required=True, help="Observation JSON configuration")
    parser.add_argument("--out", required=True, help="Destination NPZ file")
    args = parser.parse_args()
    run(args.data, args.config, args.out)


if __name__ == "__main__":
    main()
