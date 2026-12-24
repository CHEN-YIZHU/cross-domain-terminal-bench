# attrs historical scan

The new authoring branch uses an isolated checkout of the public attrs repository. The recorded scan uses the copied SWE-sweep `paperpipe/remote/scan_remote.py` entry points individually. No production pipeline, shared manifests, or publishing step was invoked.

Phase A scanned the first-parent history and fetched PR refs. Phase B used the source-and-test PRs retained by the declared filter, estimated SZZ intervals, and ranked historical base commits. A high estimated overlap does not guarantee that the bugs reproduce, that patches apply together, or that the PRs represent genuine defects. The release tag 25.1.0 and the higher-overlap mainline candidates are eligible for the next gate. The formal task has yet to be selected. Before authoring it, confirm each included PR against its issue or upstream behavior, eliminate public benchmark overlaps and separately measure F2P, P2P and patch compatibility in a fixed environment.

[Public source](https://github.com/python-attrs/attrs) · [Scan receipt](scan-receipt.json)
