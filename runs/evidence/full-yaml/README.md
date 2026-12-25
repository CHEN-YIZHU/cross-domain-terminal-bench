# fsspec 原始试做记录

[逐次状态](status.json) · [完整日志与候选产物](completed-evidence.tgz) · [归档校验](archive.json)

两家模型各完成两次有效试做。归档保留全部已结束记录及被排除的异常尝试，逐文件内容由 FILES-SHA256.json 绑定。

| Trial | 模型 | 得分 | 作答秒数 | 工具调用 |
|---|---|---:|---:|---:|
| fsspec-repository-repair__hhN7LbA | GPT-6.2 Sol | 0.0303 | 768.081 | 32 |
| fsspec-repository-repair__4CiAZQC | GPT-6.2 Sol | 0.0909 | 536.016 | 44 |
| fsspec-repository-repair__5XehryG | deepseek-v4.1-flash-1017 | 0 | 5584.922 | 1047 |
| fsspec-repository-repair__67D8Fib | deepseek-v4.1-flash-1017 | 0 | 5758.686 | 1000 |

[按模型与次序展开的完整记录](../model-runs/README.md)。两次 DeepSeek 均正常达到 1000 轮上限并得到有效零分。每次 Worker 预检、独立 verifier 和当前测试包哈希均已核对。
