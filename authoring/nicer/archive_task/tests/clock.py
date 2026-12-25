"""Independent PINT transit-time mapping for the phase-connection verifier."""

import io

from astropy import units as u
from astropy.io import fits
from astropy.time import Time
from astropy.utils import iers
from loguru import logger
import numpy as np
from pint.models import get_model
from pint.observatory.satellite_obs import get_satellite_observatory
from pint.toa import get_TOAs_array
from scipy.interpolate import CubicSpline


def reference_clock(header, starts, stops, orbit_path, kernel, name):
    """Interpolate the smooth PINT correction, preserving the local time at each event."""
    iers.conf.auto_download = False
    logger.remove()
    get_satellite_observatory(name, str(orbit_path),
                              apply_gps2utc=False, overwrite=True)
    model = get_model(io.StringIO(
        "PSR J0534+2200\nRAJ 05:34:31.9392\nDECJ +22:00:52.164\n"
        "F0 29.64\nPEPOCH 57970\nEPHEM DE421\nCLOCK TT(TAI)\nUNITS TDB\n"
    ))
    assert abs(model.RAJ.quantity.to_value(u.deg) - header["RA_OBJ"]) < 1e-8
    assert abs(model.DECJ.quantity.to_value(u.deg) - header["DEC_OBJ"]) < 1e-8

    def pint_clock(met):
        tt = Time(header["MJDREFI"], header["MJDREFF"] + met / 86400, scale="tt", format="mjd")
        times = get_TOAs_array(tt, obs=name, ephem=str(kernel),
                              include_bipm=False, planets=False, model=model)
        return (model.get_barycentric_toas(times).to_value(u.d) -
                np.longdouble("57970")) * 86400

    with fits.open(orbit_path) as hdus:
        orbit = hdus["ORBIT"]
        met = orbit.data["TIME"] + orbit.header["TIMEZERO"]
    segments = np.split(met, np.flatnonzero(np.diff(met) > 120) + 1)
    interpolators = []
    for segment in segments:
        covered = (starts >= segment[0]) & (stops <= segment[-1])
        if not covered.any():
            continue
        lo, hi = float(starts[covered].min()), float(stops[covered].max())
        knots = np.linspace(lo, hi, int(np.ceil(hi-lo)) + 1)
        spline = CubicSpline(knots, pint_clock(knots) - (knots - lo))
        midpoints = (knots[1:] + knots[:-1])[::47] / 2
        error = np.max(np.abs(pint_clock(midpoints) - ((midpoints - lo) + spline(midpoints))))
        if error > 5e-7:
            raise RuntimeError(f"PINT interpolation cross-check failed: {error:.3g} seconds")
        print("PINT interpolation midpoint max error (s)", float(error), flush=True)
        interpolators.append((lo, hi, spline))

    def corrected(met, epoch):
        result = np.full(met.shape, np.nan)
        for lo, hi, spline in interpolators:
            inside = (met >= lo) & (met <= hi)
            result[inside] = (met[inside] - lo) + spline(met[inside]) + (57970 - epoch) * 86400
        if not np.isfinite(result).all():
            raise RuntimeError("requested time outside supported orbit segments")
        return result

    return corrected


