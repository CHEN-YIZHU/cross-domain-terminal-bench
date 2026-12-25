# fsspec 原始试做记录

[逐次状态](status.json) · [完整日志与候选产物](completed-evidence.tgz) · [归档校验](archive.json)

归档保留已结束的有效作答及被排除的异常尝试。每次包含 Harbor 配置、完整可观测轨迹、工具动作、原始签名、候选补丁、独立 verifier 输出和最终结果。逐文件内容由 FILES-SHA256.json 绑定。模型认证留在宿主。

| Trial | 模型 | 得分 | 作答秒数 | 工具调用 |
|---|---|---:|---:|---:|
| fsspec-repository-repair__hhN7LbA | GPT-6.2 Sol | 0.0303 | 768.081 | 32 |
| fsspec-repository-repair__4CiAZQC | GPT-6.2 Sol | 0.0909 | 536.016 | 44 |
| fsspec-repository-repair__5XehryG | deepseek-v4.1-flash-1017 | 0 | 5584.922 | 1047 |

[按模型与次序展开的记录](../model-runs/README.md)。DeepSeek 第一次正常达到 1000 轮限制并判为 0 分；第二次已完成 1000 轮、作答 95.98 分钟，正在独立判分。API 异常和调度取消的重复项分别记录，不计入有效成绩。
