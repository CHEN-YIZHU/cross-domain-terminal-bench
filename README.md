# Terminal-Bench V3

Two CPU-only Harbor tasks with separate verifier instances. [V3 provenance and baseline history](PROVENANCE-V3.md)

| Task | Domain | Work |
| --- | --- | --- |
| `fsspec-cache-recovery` | Software engineering | Repair cache metadata ordering, exclusive creation, batch text options, and reader lifetime in a pinned fsspec checkout. |
| `nicer-crab-timing` | Scientific computing | Reduce real NICER events to a barycentric frequency search, energy-resolved pulse profile, and phase exposure. |

The task sources, hidden checks, and solution are distinct. The historical `notebook-rebase` and `settlement-desk` folders are retained for provenance. The V3 runner selects the two tasks above explicitly. Use the original repository and [V2 README](README-V2.md) to rerun the old benchmark.

Install Harbor 0.31.0 and Python 3.12. The official Docker path targets Linux/amd64 and uses a digest-pinned Python base image. Stage that image in the local Docker cache before an offline build. Unpack the offline wheel archive and set `V3_WHEELS` to the directory containing `cache/` and `science/`. To fetch the same hash-locked wheels during connected preparation, run `python3 -m harness.v3.prepare --online`. The default wheel directory is `vendor/v3-wheels`.

```sh
./run.sh --mode controls
```

The runner verifies wheel hashes, lints the task definitions, and runs Oracle twice, NOP once, and a negative control once for each task. It saves individual Harbor trials, score details, and a summary under `runs/`. `--task` restricts execution to one task. Set `BENCH_BACKEND=rle`, `V3_RLE_CREDENTIALS` and `V3_COMPANY_HARBOR` to reproduce on the authorized company RLE installation. The last variable points to its compatible `src` directory. RLE credentials remain outside the repository. [Devcpu entry point](harness/v3/devcpu.sh)

New RLE sessions request **1 CPU / 4096 MiB** with limits of **4 CPU / 16384 MiB**. This is a per-session submission setting scoped to this project. The resource selection is recorded for new runs. To replay a recorded model comparison, check out its recorded freeze tag; the earlier comparison tags use their original 2 CPU / 8192 MiB limits. [RLE resource profile and verification](research/v3/RLE-RESOURCES.md)

Use the same task files with your own Harbor agent and its documented host-side authentication. For Docker, first run `python3 -m harness.v3.prepare --for-docker`. Then invoke Harbor directly:

```sh
harbor run -p tasks/fsspec-cache-recovery -a YOUR_AGENT -m YOUR_MODEL -k 2 -r 0
```

The matched API comparison uses the Harbor Messages Terminal agent. Supply `ANTHROPIC_BASE_URL`, the authorized key referenced by `BENCH_KEY_ENV` (default `ANTHROPIC_API_KEY`), and any required `ANTHROPIC_CUSTOM_HEADERS` in the host environment. Once the freeze is recorded, run `./run.sh --mode model`. The serving endpoint must report `deepseek-v4.1-flash-1017` for the DeepSeek alias and the exact GPT identifier for GPT. Model calls happen on the host. The recorded RLE jobs requested no-network mode. A trial successfully fetched a package from the configured PyPI mirror, so this execution profile has not established complete network isolation. Hidden tests are transferred to a separate verifier session.

The official reward is binary. Report each trial reward and whole-task success rate with F2P/P2P for software or scientific checks per configuration. An unchanged fsspec checkout passes 297 P2P checks and zero of 23 F2P checks. Recompute the archived trial breakdown by supplying the fsspec NOP verifier's `details.json` as `--cache-nop` to `python3 harness/v3/summarize.py runs/evidence/v3/model-trials`. [Report](REPORT.md) · [Structured scores](runs/evidence/v3/model-summary.json)

The NICER input is a detector subset of observation 1013010101 and uses the JPL DE421 ephemeris. This work uses data and software from NASA/GSFC HEASARC. [NICER source manifest](tasks/nicer-crab-timing/SOURCES.json) · [HEASARC data policy](https://heasarc.gsfc.nasa.gov/docs/heasarc/data_policy.html)

The SWE-sweep method reference is retained as an independent copy. The RLE adapter uses a new owned session per environment and never starts any reference production pipeline. [Pipeline reference](tools/reference_pipeline/README.md)

For another endpoint that implements Messages streaming and native tool calls, use `python3 -m harness.v3.supplement --model EXACT_SERVED_ID --out runs/new-supplement` inside the configured RLE host environment. Use `--anonymous-base-url BASE_URL` for an authorized anonymous service. The probe checks the model identity and tool protocol before starting trials. Supplemental results use the same tasks, Agent and budget and remain separate from the frozen matched matrix.
