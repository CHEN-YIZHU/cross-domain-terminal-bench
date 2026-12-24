# Recover and measure the Crab pulse in a NICER observation

Build `/app/analyze.py`, a reusable offline reduction for the supplied event list. Given an energy selection and observing window, produce the timing search and phase-resolved counts and exposure. The dataset contains actual NICER photons from HEASARC observation 1013010101, limited to detector 0 and the archive's common good-time intervals (GTIs). The assigned phase origin is conventional. This is a counting analysis without a spectral response, detector livetime correction, or absolute phase calibration.

Run your program as:

```sh
python /app/analyze.py --data /app/data --config /app/data/observation.json --out /tmp/timing.npz
```

The evaluator collects only `/app/analyze.py` and reruns it with the supplied data and other configurations of the same schema. All configurations select a nonempty set of events and GTIs, use times within the supplied orbit coverage, and have band edges covering the entire selected PI range. NumPy, SciPy, Astropy, PINT (pulsar timing), and the local DE421 kernel are available. No network access is required.

1. Interpret the FITS `EVENTS` and `GTI` extensions in their native TT frame. The physical mission time in seconds is the column value plus the extension's `TIMEZERO`. The TT epoch is the sum of `MJDREFI` and `MJDREFF`. Clip native GTIs against `tt_window`. Use half-open intervals for windows, GTIs, and PI selections. PI is nominally 10 eV/channel. Report selected zero-based source row indices in original order.
2. Map selected event times **and both endpoints of each clipped GTI** to the Solar System barycenter. Use the FITS source coordinates (ICRS), the supplied local DE421 kernel and the spacecraft positions in the orbit FITS `ORBIT` extension (`X,Y,Z` in metres, cubic interpolation in mission time). The orbit has a long gap between the two observing segments, with no GTI in the gap. Use TT(TAI) with no extra BIPM or GPS clock corrections and report TDB seconds relative to `epoch_tdb_mjd`. Include geometric light travel, the spacecraft position–Earth velocity relativistic term, and solar Shapiro delay (no other planets' Shapiro delays). PINT with the supplied orbit, coordinates and kernel is one valid method. Match the stated model within 5 microseconds across the dataset.
3. Search the uniformly specified frequency grid. If `frequency_grid=[a,d,n]`, evaluate `a+i*d` Hz, for `i=0…n-1`. With `phi=2*pi*f*t` for barycentric seconds `t`, compute the two-harmonic statistic `Z²₂ = 2/N * (|sum exp(i*phi)|² + |sum exp(2i*phi)|²)`. Report the maximum's grid index, choosing the first if exactly tied. Subtracting a common time from all events for the power calculation is allowed.
4. Fold the events at that grid frequency, with phase `(f*t) mod 1` from the specified epoch. Count events in the given half-open PI bands and equal phase bins. Independently integrate the time spent in each phase bin **over the union of the mapped GTIs**, treating phase as linear in barycentric seconds between their endpoints. Count contributions from partial cycles and wraps. This exposure is measured in barycentric seconds, shared by the energy bands. Do not infer it from photon counts.

Write an NPZ with these numeric arrays (no object arrays). Integer arrays can use any ordinary integer width. Use float64 for time values.

| Key | Shape | Meaning |
|---|---|---|
| `rows` | `(N,)` | Selected source row indices |
| `tt_gti` | `(K, 2)` | Clipped GTI endpoints in native TT mission seconds, chronological |
| `bary_time` | `(N,)` | Barycentric event seconds in the same row order |
| `bary_gti` | `(K, 2)` | Barycentric endpoints corresponding to `tt_gti` |
| `power` | `(n,)` | The search statistic on the given grid |
| `best_index` | scalar | Maximizing grid index |
| `counts` | `(len(band_edges_pi)-1, phase_bins)` | Photon counts by PI band and phase |
| `exposure` | `(phase_bins,)` | Barycentric exposure by phase |
