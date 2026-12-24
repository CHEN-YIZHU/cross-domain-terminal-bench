# RLE 资源配置

新建的 V3 RLE 会话按委托指定规格设置。Harbor 的公司 RLE 适配层将请求和上限传给创建会话接口，运行中的会话不重新配置。

| 设置 | 默认值 | 环境变量 |
| --- | ---: | --- |
| CPU 请求 | 1 核 | `V3_RLE_CPU_REQUEST` |
| 内存请求 | 4096 MiB | `V3_RLE_MEMORY_REQUEST_MB` |
| CPU 上限 | 4 核 | `V3_RLE_CPU_LIMIT` |
| 内存上限 | 16384 MiB | `V3_RLE_MEMORY_LIMIT_MB` |

在 `hb-cce-aboard` 的独立 CPU 会话验证了请求载荷和实际运行上限。cgroup 的 `cpu.max` 为 `400000 100000`，`memory.max` 为 `17179869184` 字节。会话使用 no-network 配置，验证完成后已确认销毁。[验证回执](../../runs/evidence/v3/resources/rle-1c4g-to-4c16g.json)

之前已按旧资源档运行的模型批次通过各自冻结标签回放。比较同一组模型时须使用同一资源配置，并在汇总中注明。SDK 背景见 [RLE SDK 资源超发说明](https://ku.baidu-int.com/knowledge/HFVrC7hq1Q/IBJkjEp1-x/1Nx4X2m8BT/ozwyX2vb8q5x7a)。
