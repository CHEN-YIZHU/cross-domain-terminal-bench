# Fixed software environment

The agent and verifier use separate prebuilt images pinned by digest in task.toml. Both contain the baseline repository; only the verifier receives hidden tests. An authorized registry connection or RLE image runner prepares these images before offline task execution.

RLE reserves 1 CPU and 4096 MiB, with limits of 4 CPUs and 16384 MiB.
