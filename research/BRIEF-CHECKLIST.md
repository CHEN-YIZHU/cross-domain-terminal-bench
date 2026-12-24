# 原始简报逐项对应

依据委托提供的《Take-home：跨领域 Terminal-Bench 任务构建》。项目以原有题为基线接续开发，未声明能证明导入前的原创历史。

| 简报要求 | 交付位置及证据 |
|---|---|
| 两个不同领域，至少一个非专长 | S1 为 D1 协作编辑修复，F1 为 D7 模拟对账及决策，F1 非专长 |
| 两题不可同骨架换皮 | 不同状态接口、目标、数据、解法和判分，见 tasks 与 research/DESIGN.md |
| 原创任务 | 自建工作区及合成事故，借鉴工作流，来源在研究设计中列明 |
| Harbor 格式 | 两份 instruction、task.toml、environment、solution、tests，lint 与复跑记录 |
| CPU、离线、可复现 | 固定 OCI 摘要、wheel 校验、无网命名空间及受限候选子进程 |
| 每题至少两次真实 Agent | runs/evidence/v2 中独立工具轨迹、包、判决、token 和异常记录 |
| ./run.sh 无人值守构建验证汇总 | README 的两种运行路径，默认执行控制，指定 Agent 后执行真实试做 |
| 评审方接入自己的 Agent | README 的 terminus-2、自定义 Agent 和 Messages 适配器示例 |
| 完整 Git 历史，不 squash | 当前仓库自导入起全部阶段提交，旧历史按委托排除，PROVENANCE.md 公开差距 |
| tasks、harness、runs | 仓库根目录及 runs/evidence |
| REPORT.md 约 3000 字以内 | 正文包括工具、成本、两题动机与难点、验证和实测、非专长独立核验、放弃方案、不足和复跑预估 |
| AI 指令配置原样保留 | harness/messages_agent.py 的实际系统提示和工具定义、运行配置及阶段设计；个人 MCP 和鉴权配置不交付 |
| Oracle 稳定、NOP 零分 | 多批两题各五次 Oracle、NOP、伪造满分负对照，原始独立判分日志 |
| 真实性抽查和刷分 | research/MATRIX.md、扩展审计、ANALYSIS.md 最小反例与实际工具动作 |
| 最终独立复跑 | 交付的 ACCEPTANCE.log、两个全新来源的 summary 和 SHA256SUMS |

REPORT.md 为必交正文。report/REPORT.tex 与 report/REPORT.pdf 为同内容的排版版，详细试做分析另放 ANALYSIS.md，避免用正文篇幅替代证据。
