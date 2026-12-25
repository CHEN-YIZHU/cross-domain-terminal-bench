# 当前任务证据

本目录保存当前两道任务的控制验收、八次有效模型试做与独立判分证据。

| 位置 | 内容 |
|---|---|
| [最终全新克隆验收](final-acceptance/README.md) | 新 clone、新 venv 中默认 ./run.sh 全部通过，10 组、12 次执行及展开日志 |
| [GPT 请求重试验证与部署](gpt-request-retries/README.md) | 有限重试、故障注入测试、冻结代码和部署回执 |
| [两题逐模型、逐次记录](model-runs/README.md) | 每题两个模型各两次，八次有效记录完整展开 |
| [一次完整运行，展开记录](complete-run/README.md) | 前轮冻结提交的默认 ./run.sh 控制及全部日志 |
| [软件题逐次记录](full-yaml/README.md) | 正式配置、有效完成记录、候选补丁与独立判分 |
| [当前完整控制](current-controls/summary.json) | 两题完整审计 17 组、19 次执行的汇总与日志归档 |
| [干净克隆验收](clean-clone/acceptance.json) | 全新 clone 的默认 ./run.sh 回执与完整记录 |
| [逐次状态](evaluation-status/latest-verified.json) | 当前任务的模型标识、完整作答状态、得分、token、耗时及网关异常 |
| [软件题当前 Oracle](software-current/oracle-evidence.tgz) | 普通联合参考补丁两次 99/99、F2P/P2P 与当前测试包哈希回执 |
| [科学题控制](nicer-archive-controls/initial-gate.json) | Oracle、白卷、错误解与等价解的逐次判分 |
| [科学题有效模型日志](nicer-archive-models/completed-evidence.tgz) | 四条有效作答及三条 API 异常的完整轨迹、代码和判分；附 SHA-256 和逐文件清单 |
| [科学题控制日志](nicer-archive-controls/controls-evidence.tgz) | 独立 verifier 与网络探针完整记录 |

当前八次有效试做均已完成，原始轨迹在逐次目录和归档中保留；源运行目录、凭据扫描与内容哈希随记录保存。API 异常与有效作答分别统计。模型工作区仅获得公开任务输入。
