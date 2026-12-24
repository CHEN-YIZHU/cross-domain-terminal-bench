## Reconstruct the books

All amounts are integer cents in a single currency. Dates are inclusive ISO YYYY-MM-DD in the same timezone. `cutoff` is the as-of day. `holidays` lists non-working dates in addition to Saturdays and Sundays. IDs are opaque nonempty ASCII strings. `opening` maps all merchants to their opening reserves.

- `batches` contains distinct `id, pool, merchant, date` records. The date is the contractual settlement date. Include only dates through cutoff. A merchant may use multiple pools.
- `events` rows have `id, batch, date, kind, cents`. Use the effective events in exports.md. Distinct IDs always count. Ignore rows dated after cutoff and rows for future batches. Amounts are positive magnitudes. Net per included batch is `sale - refund - fee - hold + release`. Closing reserve per merchant is opening plus holds minus releases, even on pending batches. Nets are positive and reserves nonnegative. No prior advances.
- `bank` rows have distinct `id`, `pool`, `date`, `cents`, `eligible` and `memo`. Ignore deposits after cutoff. A batch is eligible if in the same pool, listed in eligible, and the deposit date is from the batch date through its second following business day, inclusive. Count business days strictly after the batch date. Calendar dates inside the window are allowed. A non-null memo gives the exact unordered batch ID list and must also pass all checks.

## What can safely be released?

Every included bank row must be explained by exactly one or two different whole eligible batches of **one merchant**, whose nets sum exactly to that deposit. A batch can be used at most once. Other batches may remain pending. Each pool has at least one feasible assignment. All assignments satisfying the evidence are possible. Pools share no constraints apart from the global query budget.

A receipt for one included deposit reveals its exact unordered batch set. Choose up to two **distinct** deposits per path across the entire book. You may choose the second after seeing the first. The next action must depend only on results observed so far. You may stop early. No probabilities or query fees.

At every stopping point report the largest amount each merchant can safely receive given every full assignment still consistent with the answers. For a merchant this is the minimum, over those assignments, of their total credited deposits. A merchant's aggregate can be certain even when individual rows are ambiguous. Include zeros. Among all valid plans **maximize the worst-case sum of these amounts** over all reachable leaves. Any optimal plan is accepted. Pay exactly the per-merchant maxima at every leaf even when that leaf does not set the worst case.

## Required structure

Return exactly `{"net":{batch_id:cents,...},"closing":{merchant:cents,...},"unqueried":{merchant:cents,...},"options":{bank_id:[[batch_id,...],...],...},"plan":node}` for included batches and all merchants. Before asking anything, unqueried gives the per-merchant safe maxima (zeros included). For each included deposit, options lists each distinct batch set appearing in at least one full feasible assignment exactly once, including already certain rows. Order within and between sets is immaterial. Each node is exactly one of

- `{"pay":{merchant:cents,...}}`
- `{"ask":"bank_id","branches":[{"batches":["batch_id",...],"then":node},...]}`

Cover every distinct reachable answer to that question exactly once and no impossible answers. Order of branches and order within a batch set do not matter. Do not include a self-reported score. Use all evidence, including already identified deposits. For the demo the correct worst-case sum is 55,000 cents, compared with 50,000 if the two questions must both be chosen in advance.

Each case has 1–12 independent pools. Each pool has 1–8 included batches and 0–5 included bank rows, at most 96 feasible local assignments and at most six distinct feasible answers per row. The Cartesian product can be enormous. Input size is below 1 MiB. Each callback gets exports for the entire book including any irrelevant future records. The tests include different books, ordering, dates and amounts.
