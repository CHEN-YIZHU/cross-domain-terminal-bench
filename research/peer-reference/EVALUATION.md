# fsspec 仓库级缺陷修复：当前评测

当前任务含 99 个评分缺陷、434 个唯一 F2P 和 1,808 个固定原生 P2P。逐缺陷 P2P 去重为 601 个节点。评分采用完全修复比例与原生回归门禁。

## 正式同条件试做

软件题正在验收修正后的运行环境。验收通过后，两家模型分别重新运行两次，采用相同 Mini-SWE-agent 2.4.6、1,000 步、12 小时、max_tokens=128000 和 Bash 120 秒预算。

| 模型与次序 | 得分 | 完全修复 | F2P | 原生 P2P | 逐缺陷 P2P | 作答分钟 |
|---|---:|---:|---:|---:|---:|---:|
| GPT 第 1 次 | 待新试做 | — | — | — | — | — |
| GPT 第 2 次 | 待新试做 | — | — | — | — | — |
| deepseek-v4.1-flash-1017 第 1 次 | 待新试做 | — | — | — | — | — |
| deepseek-v4.1-flash-1017 第 2 次 | 待新试做 | — | — | — | — | — |

前批终端封禁 socket()，使 pytest_rerunfailures 插件和本地 HTTP 测试受阻。该批已归入环境异常，原始观测值与撤回原因保存在状态索引。软件题另有两条 GPT 网关异常，分别为 HTTP 503 和 stream error。环境异常与 API 异常均单列。

修正后的每次试做先通过实际 Worker 执行：验证身份、工作区隔离、回环通信及完整公共原生回归基线。控制门禁通过并核对任务和运行器哈希后，才调用模型。模型标识以服务实际返回为准，DeepSeek 必须返回 deepseek-v4.1-flash-1017。

[来源与选择状态](SELECTION.md) · [当前逐次记录](../../runs/evidence/evaluation-status/latest-verified.json) · [环境异常证据](../../runs/evidence/evaluation-status/software-network-reclassification.json)
