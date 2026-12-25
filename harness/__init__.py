
"""Public configuration names, with compatibility for archived run adapters."""
import os

for _name in ("WHEELS", "COMPANY_HARBOR", "RLE_CREDENTIALS", "RLE_CPU_REQUEST",
              "RLE_CPU_LIMIT", "RLE_MEMORY_REQUEST_MB", "RLE_MEMORY_LIMIT_MB"):
    if os.environ.get("BENCH_" + _name):
        os.environ["V3_" + _name] = os.environ["BENCH_" + _name]
