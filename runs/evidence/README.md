# 当前任务证据

本目录保留当前选定的 fsspec 仓库级缺陷修复与 NICER 目录审查、多观测计时的证据。历史版本轨迹和旧题归档已从交付工作区清理，保留本轮实际开发的增量 Git 记录。

| 位置 | 内容 |
|---|---|
| [GPT 请求重试验证与部署](gpt-request-retries/README.md) | 有限重试、故障注入测试、冻结代码和部署回执 |
| [两题逐模型、逐次记录](model-runs/README.md) | 每题两个模型各两次；已完成记录完整展开，进行中记录保留快照 |
| [一次完整运行，展开记录](complete-run/README.md) | 全新 clone 中默认 ./run.sh 的 10 组、12 次执行及全部日志 |
| [软件题Agent 配置 轨迹](full-yaml/README.md) | 正式配置、有效完成记录、候选补丁与独立判分 |
| [当前完整控制](current-controls/summary.json) | 两题完整审计 17 组、19 次执行的汇总与日志归档 |
| [干净克隆验收](clean-clone/acceptance.json) | 全新 clone 的默认 ./run.sh 回执与完整记录 |
| [逐次状态](evaluation-status/latest-verified.json) | 当前任务的模型标识、完整作答状态、得分、token、耗时及网关异常 |
| [软件题当前 Oracle](software-current/oracle-evidence.tgz) | 普通联合参考补丁两次 99/99、F2P/P2P 与当前测试包哈希回执 |
| [科学题控制](nicer-archive-controls/initial-gate.json) | Oracle、白卷、错误解与等价解的逐次判分 |
| [科学题有效模型日志](nicer-archive-models/completed-evidence.tgz) | 四条有效作答及三条 API 异常的完整轨迹、代码和判分；附 SHA-256 和逐文件清单 |
| [科学题控制日志](nicer-archive-controls/controls-evidence.tgz) | 独立 verifier 与网络探针完整记录 |

当前试做原始轨迹保留在自有 devcpu 运行目录，位置记录在逐次状态的 directory 字段；完结后按凭据扫描与内容校验流程收集。API 异常与有效作答分别统计。模型工作区仅获得公开任务输入。
