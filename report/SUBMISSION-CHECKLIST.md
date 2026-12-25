# 交付验收清单

| 要求 | 已核验证据 |
|---|---|
| 两个不同领域，至少一个非专长 | 软件工程为作者专业领域，NICER 科学计算为非专长领域；两题分别要求仓库修复和真实观测分析 |
| 真实来源与原创性审查 | fsspec 固定上游锚点、生成快照、镜像与题包哈希；NASA 产品逐文件固定来源与哈希。公开重叠核对覆盖三个官方目录及相近旧题，范围和生成归属在来源附录披露 |
| Harbor task format | tasks 恰有两题，每题提供 instruction.md、task.toml、environment、solution 和 tests |
| CPU、离线、独立 verifier | RLE 实测及网络探针归档；候选和 verifier 独立 session，模型认证在宿主 |
| Oracle、白卷及刷分审计 | 默认入口 10 组、12 次执行全部通过；两题 Oracle 各两次为 1、白卷为 0。扩展审计 17 组、19 次执行，包含科学等价解 |
| 前沿 Agent 重复试做 | GPT-6.2 Sol 与 deepseek-v4.1-flash-1017 每题各两次有效记录，共八次；API 异常另列 |
| 无人值守 ./run.sh | 全新 clone、新 venv，离线安装宿主依赖，根目录原命令退出码 0；任务与运行器哈希一致，工作树干净 |
| README 和评审接入 | 说明文件结构、RLE/Docker 前提、固定镜像、API URL/key、模型、Agent 及统一运行入口 |
| 报告和工具声明 | REPORT.md 正文约 3000 字以内；列明工具、模型、任务价值、难点、判分依据、非专长独立核验、耗时、token、取舍与边界 |
| 日志及结果一致 | 八次原始 Harbor Trial、候选产物、分项判分和用量逐项核对 README、REPORT 与 runs；逐文件哈希验证通过 |
| Git 与构建材料 | 保留本轮仓库全部增量提交、AGENTS.md、Agent 配置、authoring 代码及方法参考；交付 Git bundle 和含 .git 的压缩包 |

[最终验收回执](../runs/evidence/final-acceptance/acceptance.json) · [逐次模型记录](../runs/evidence/model-runs/README.md) · [公开重叠核对](../research/provenance-audit/README.md) · [科学独立核验](../research/nicer-joint/ARCHIVE-VALIDATION.md)

复跑环境须具备 README 中声明的授权 RLE 接入，或导入固定 Docker 镜像。fsspec 的候选 Python 和 pytest 共享低权限解释器，安全结论以隔离边界和归档攻击对照为范围。科学正确性由交叉实现、手算及新增观测审计支持；领域专家仍可按公开规则复核。
