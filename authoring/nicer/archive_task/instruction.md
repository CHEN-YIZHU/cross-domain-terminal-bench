# Audit a NICER observation collection and connect the Crab pulse phase

Build `/app/analyze.py` to reduce a collection of real NASA NICER products and fit one shared quadratic spin model for PSR B0531+21. The directory contains products from several observations and byte-identical copies from repeated downloads. Incorrect product selection changes the inferred evidence and the exposure-normalized pulse profile.

```
python /app/analyze.py --data /app/data --config /app/data/fit.json --out /tmp/timing.json
```

All dependencies and the DE421 kernel are available offline. The evaluator reruns your source with the same configuration schema, different PI selections, requested TT windows and phase-bin counts. Only `/app/analyze.py` is collected.

## Product audit

Inspect all regular files under `data/products`. Read FITS metadata to distinguish `EVENTS` (with `GTI`) from `ORBIT`. Determine the observation ID from all extensions that contain `OBS_ID`, requiring agreement. Some event subsets retain the ID only in `GTI`. The public `products.json` documents archive and subset provenance, including byte hashes. Filenames are labels and are not a selection rule.

Use event products only for configured `visits`, with `TIMESYS=TT`, `TIMEREF=LOCAL` and `CLOCKAPP=True` in `EVENTS`. Match the same observation's orbit. An orbit's `CLOCKAPP=False` is normal and does not disqualify it. Deduplicate byte-identical products by SHA-256, choosing either copy. Every eligible distinct product for a configured visit must be used once. The supplied collection has one distinct eligible event product and one distinct orbit for each requested visit. Other observations are not requested. Supplied requested products have consistent identity and clock metadata. No raw instrument recalibration is required.

Return an `audit` array with one object per physical product file. Each object has exactly `file` (relative to `products/`), `sha256`, `kind` (`EVENTS` or `ORBIT`), `obsid`, and `status`. Allowed statuses are `used`, `duplicate`, `unrequested`. Mark the one representative of each selected byte identity `used`, its other physical copies `duplicate`, and products from unrequested observations `unrequested`. `duplicate` is also accepted for an unrequested product that really is a byte-identical copy. Renaming or reordering files must not alter the scientific result.

## Selection and clocks

The configuration gives `visits`, half-open `pi_range`, `detector_ids` (or null for all supplied detectors), `tt_windows` keyed by every requested observation, `epoch_tdb_mjd`, inclusive frequency and derivative bounds, and `phase_bins`. A visit's null `tt_windows` means its entire native GTI union. Otherwise use the union of the supplied half-open windows intersected with the native GTI union. Overlapping windows count once. Clip intervals before computing exposure. All configured selections are nonempty.

Each FITS extension has its own `TIMEZERO` and `MJDREFI + MJDREFF`. Add the extension's `TIMEZERO` to stored times. Account for its epoch when comparing times across extensions. Supplied epochs agree. Select event rows by the effective GTI union, PI and detector mask, preserving source order. Exposure is independent of the energy and detector masks.

Correct selected events and effective interval endpoints to Solar System barycentric TDB seconds relative to the configured epoch. Use the event header ICRS direction, DE421, cubic interpolation of spacecraft X/Y/Z positions in metres, geometric light travel, the spacecraft position–Earth velocity relativistic term and solar Shapiro delay. Use TT(TAI), without additional BIPM/GPS corrections. Position interpolation must stay on a contiguous supported orbit segment. Samples separated by more than 120 seconds delimit segments in these products; every effective GTI is fully covered by one such segment. Gaps outside selected intervals do not disqualify an orbit. Astropy with explicit corrections and PINT are valid approaches. Time probes must agree within 5 microseconds.

## Shared phase model

For centered barycentric seconds t, use `phase(t) = f*t + 0.5*fdot*t*t`. Maximize

```
Z2 = 2/N * (abs(sum(exp(2*pi*i*phase(t))))**2
          + abs(sum(exp(4*pi*i*phase(t))))**2)
```

over all selected training events. Use one frequency and derivative across visits, with no visit-specific offsets. Training power must be at least 99% of the independently verified reference. Scientific equivalent fits satisfying these conditions are accepted.

The evaluator checks a real additional observation, not supplied to your program, using its first-harmonic phase relative to the pooled training first harmonic. The absolute circular difference must be at most 0.08 cycles. This observation has been used in task-development calibration. This is a fixed predictive consistency check, not a claim of untouched astronomical discovery.

## Output

Write one strict JSON object with exactly `audit`, `frequency_hz`, `derivative_hz_per_s`, `coherent_power`, `visits`. All numbers must be finite. `visits` is keyed exactly by requested IDs. For each visit return exactly

- `rows_before`: raw event row count before any masks, after file deduplication.
- `rows_in_gti`: count inside the effective GTI union before energy/detector masks.
- `events`: final selected event count.
- `tt_exposure_s`: effective GTI duration in native TT seconds, within 5 microseconds.
- `tdb_probes_s`: barycentric times at selected positions 0, N//2, N-1, in that order.
- `mean_h1`, `mean_h2`: arrays [real, imaginary] of each visit's mean complex phasor, within 0.00012 complex distance of recomputation at your fitted parameters.
- `phase_counts`: integer histogram of selected photons in `phase_bins` equal half-open bins of phase modulo 1.
- `phase_exposure_tdb_s`: barycentric interval duration in each phase bin, within 0.00005 seconds per bin. Integrate over the corrected effective GTIs under the same quadratic phase model. This is TDB duration; `tt_exposure_s` remains TT duration. Counts and exposure are not interchangeable.

Report `coherent_power` within the larger of 0.2 or 0.1% of independently recomputed power. Phase counts are checked at your returned parameters, propagating the stated 5-microsecond clock tolerance. A photon this close to a bin edge may belong to either adjacent bin, and total counts must still equal the selected event count. Do not distribute exposure uniformly by assumption. Use only the specified fields. The requested program must rerun from supplied data rather than relying on files outside its source.
