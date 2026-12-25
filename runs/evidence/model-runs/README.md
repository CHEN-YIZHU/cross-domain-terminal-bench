# 两题逐次模型记录

每题均按模型和次序展开保存；`run.json` 标明完成状态、实际模型 ID、工具调用、用量和耗时。已完成作答保留完整轨迹、候选产物及独立判分；运行中的目录保存截止时间明确的快照。

| 任务 | 模型 | 第 1 次 | 第 2 次 |
|---|---|---|---|
| fsspec-repository-repair | GPT-6.2 Sol | [0.0303](fsspec-repository-repair/gpt-6.2-sol/run-1/README.md) | [0.0909](fsspec-repository-repair/gpt-6.2-sol/run-2/README.md) |
| fsspec-repository-repair | deepseek-v4.1-flash-1017 | [0 · 93.08 分钟](fsspec-repository-repair/deepseek-v4.1-flash-1017/run-1/README.md) | [判分中 · 95.98 分钟](fsspec-repository-repair/deepseek-v4.1-flash-1017/run-2/README.md) |
| nicer-archive-timing | GPT-6.2 Sol | [1](nicer-archive-timing/gpt-6.2-sol/run-1/README.md) | [1](nicer-archive-timing/gpt-6.2-sol/run-2/README.md) |
| nicer-archive-timing | deepseek-v4.1-flash-1017 | [1](nicer-archive-timing/deepseek-v4.1-flash-1017/run-1/README.md) | [0](nicer-archive-timing/deepseek-v4.1-flash-1017/run-2/README.md) |

[完整模型目录索引](index.json) · [默认入口控制运行](../complete-run/README.md)

API 异常在原始科学题归档和状态中单列；本表的两次次序对应有效试做目标。已捕获的正常失败与成功一并保留。

软件题 GPT 第 2 次的响应流异常记录与独立补采分目录保留，异常作答排除正式成绩；其独立 verifier 快照仍可查阅。
