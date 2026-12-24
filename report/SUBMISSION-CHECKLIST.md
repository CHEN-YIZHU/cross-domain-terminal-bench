# 题目与提交验收

| 简报要求 | 当前证据 | 状态 |
|---|---|---|
| 两个不同领域，至少一道为非专长 | D1 修复真实 fsspec 发布链路，D4 从真实 NICER 观测恢复脉冲 | 已有两道候选 |
| 原创 Harbor 任务 | Paperpipe 按真实 commit 和 PR 复现后独立写契约及隐藏用例。科学题从 NASA 观测定义完整计时产物 | 已记录来源和已知重叠范围，各题保留题面、环境、参考解及隐藏测试 |
| CPU、离线、可复现 | 公开镜像固定 digest，作答与判分使用独立 Docker 容器，网络命名空间只有环回接口。RLE 运行也保留原证据 | 两条后端的八条门禁均已在全新克隆复跑通过。NICER 历史模型轨迹按当时网络条件解读 |
| Oracle 稳定，白卷零分 | 两题检验 Oracle、白卷与有业务意义的错误解，检查伪造满分 | 有逐次判分日志 |
| 每题至少两次真实前沿 Agent 试做 | D1 扩展预算与 D4 单观测同条件批次均为 GPT 与 DeepSeek 各两条有效作答 | [D1 完整评测摘要](../runs/evidence/fsspec-miniswe/summary.json)。D4 多观测候选两条 GPT-6.2 均得 1，DeepSeek 另行完成对照 |
| `./run.sh` 无人值守 | 默认选择两道当前候选并汇总，README 保留旧入口和评审 Agent 接入说明 | 已在 devcpu 干净工作目录验收 |
| 报告约三千字，工具和成本可查 | 主报告与可筛选的网页使用同一份实验口径，历史批次和异常明确标注 | 金额字段未由接口提供 |
| 完整交付分支历史，保留 AI 指令及配置 | 交付快照的 `tasks/` 只含两题。项目 `AGENTS.md`、运行配置和作者侧代码保留 | 冻结 RLE 版本从完整 Git bundle 的全新克隆复跑，8 项门禁全部通过。独立 Docker 验收单独记录。[冻结版回执](../runs/evidence/release-validation/runtime-clean-clone-dd4bdcb.json) |

公开 Docker 复跑已在全新 Git 克隆实测，其任务运行无需内部凭据。[独立 Docker 回执](../runs/evidence/release-validation/independent-docker-99baf51.json) · [RLE 回执](../runs/evidence/release-validation/runtime-clean-clone-dd4bdcb.json)

[主报告](../REPORT.md) · [交互页](site/index.html) · [软件题验证](../research/fsspec-io/VALIDATION.md) · [科学题验证](../research/v3/SCIENCE-SCORING.md)
