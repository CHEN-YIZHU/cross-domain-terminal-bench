# fsspec 原始试做记录

[逐次状态](status.json) · [完整日志与候选产物](completed-evidence.tgz) · [归档校验](archive.json)

归档包含已结束运行的 Harbor 配置、完整可观测轨迹、工具动作、原始签名、候选代码或补丁、verifier 输出和最终结果。`FILES-SHA256.json` 逐文件绑定内容。直接浏览的结果位于 `trials/`。模型认证信息留在宿主。

| Trial | 模型 | 任务得分 | 作答秒数 | 工具调用 |
|---|---|---:|---:|---:|
| fsspec-repository-repair__hhN7LbA | GPT-6.2 Sol | 0.0303 | 768.081 | 32 |
| fsspec-repository-repair__4CiAZQC | GPT-6.2 Sol | 0.0909 | 536.016 | 44 |

API 异常单独保留，成绩汇总仅使用正常结束且判分有效的记录。进行中的作答见逐次状态，尚无最终成绩。

按模型和次序展开的记录见 [model-runs](../model-runs/README.md)。GPT 两次有效结果已完结；DeepSeek 第一次作答 93.08 分钟，正在独立判分，第二次仍在采样。请求重试守护已确认 GPT 正常结束，未启动额外试做。
