# Connect the Crab pulsar phase across NICER visits

Build `/app/analyze.py` to fit one quadratic spin model to the supplied, separated NICER visits. These are real HEASARC observations of PSR B0531+21. Observed photons and good-time intervals are preserved from the archive. Fit the visits together so that the model predicts a shared pulse phase at times between visits.

```sh
python /app/analyze.py --data /app/data --config /app/data/fit.json --out /tmp/timing.json
```

The configuration gives the training observation IDs, a half-open `pi_range` in instrument channels, a barycentric epoch `epoch_tdb_mjd`, and inclusive parameter bounds `frequency_range_hz` and `derivative_range_hz_per_s`. Each observation has `<id>.events.fits.gz` and `<id>.orb.gz`. The DE421 kernel and installed scientific libraries are available offline. The evaluator reruns your source on configurations with the same schema. There are no empty selections.

For each visit:

- Read the native TT `EVENTS` and `GTI` extensions. Add the extension's `TIMEZERO` to its stored times. Use the half-open union of native GTIs and the given PI filter. Keep the original event order. Report exposure as the total duration of the GTIs in native TT mission seconds, independently of the PI filter.
- Correct event arrival times to the Solar System barycenter, in TDB seconds relative to the given epoch. Use the event header ICRS direction, TT epoch `MJDREFI + MJDREFF`, the local DE421 kernel, and cubic interpolation of the `ORBIT` extension's spacecraft positions (`X,Y,Z` in metres) on the relevant covered segment. Include geometric light travel, the spacecraft position–Earth velocity relativistic term, and solar Shapiro delay. Use TT(TAI), without additional BIPM or GPS corrections. Astropy with explicit corrections and PINT with the supplied orbit are valid approaches. Time probes must agree to 5 microseconds.

For a model with frequency `f` in Hz and frequency derivative `fdot` in Hz/s, define

```
phase(t) = f*t + 0.5*fdot*t*t
Z2 = 2/N * (abs(sum(exp(2*pi*i*phase(t))))**2
          + abs(sum(exp(4*pi*i*phase(t))))**2)
```

Maximize the coherent statistic `Z2` over the given parameter bounds, pooling all selected photons. Use a single model on the common epoch. Visit-specific phase offsets would remove the evidence needed to connect the observations. The score need only be within 1% of the verified reference on the training events. If several peaks have equivalent scientific performance, any fit meeting the checks is valid. The evaluator uses additional observations that your program does not receive. In each, the first-harmonic phase must align with the pooled training phase within 0.08 cycles in circular distance.

Write a JSON object with the following fields:

- `frequency_hz`, `derivative_hz_per_s`, and `coherent_power` for the returned model. Report the coherent power within the larger of 0.2 or 0.1% of the power recomputed at your parameters.
- `visits`, an object keyed exactly by the configured training observation IDs. For each visit return `events` (selected count), `tt_exposure_s` (within 5 microseconds), and `tdb_probes_s`, the three barycentric times at positions `0, N//2, N-1` of the selected visit. Also return `mean_h1` and `mean_h2`, the real and imaginary parts of the mean complex phasor for each harmonic at the returned model. Use arrays of two numeric values. Each mean phasor must be within 0.00012 in complex distance of the recomputed value.

Use only the listed fields and finite JSON numbers. Only `/app/analyze.py` is collected. Keep your solution self-contained and use the supplied data and dependencies.
