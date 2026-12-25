# NICER 原始试做记录

[逐次状态](status.json) · [完整日志与候选产物](completed-evidence.tgz) · [归档校验](archive.json)

归档包含已结束运行的 Harbor 配置、完整可观测轨迹、工具动作、原始签名、候选代码或补丁、verifier 输出和最终结果。`FILES-SHA256.json` 逐文件绑定内容。直接浏览的结果位于 `trials/`。模型认证信息留在宿主。

| Trial | 模型 | 任务得分 | 作答秒数 | 工具调用 |
|---|---|---:|---:|---:|
| task__FbpHJDY | deepseek-v4.1-flash-1017 | 1.0 | 6343.147 | 493 |
| task__o6iYoFJ | deepseek-v4.1-flash-1017 | 0.0 | 7623.324 | 470 |
| task__nSzmPm9 | GPT-6.2 Sol | 1.0 | 474.962 | 16 |
| task__zazwNJB | GPT-6.2 Sol | 1.0 | 350.646 | 12 |

API 异常单独保留，成绩汇总仅使用正常结束且判分有效的记录。进行中的作答见逐次状态，尚无最终成绩。
