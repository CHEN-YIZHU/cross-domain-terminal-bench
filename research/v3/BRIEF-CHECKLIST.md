| 简报要求 | V3 证据 |
| --- | --- |
| 两个领域、至少一道非专长题 | fsspec 软件工程 D1；真实 NICER 科学计算 D4，独立 PINT 验证、手算和公开数据来源 |
| Terminal-Bench 风格，不能照搬公开基准 | 两个 Harbor 任务，各有独立题面、工作区、提交格式和隐藏判分；有界查重记录见 [验证附录](VALIDATION.md) |
| CPU 离线与可复现 | 锁定源码、数据、容器镜像与 wheel；新建 RLE 作答和判分会话；`run.sh` 执行 lint、Oracle、NOP、负对照和汇总 |
| 稳定 Oracle、白卷零分、判分可信 | 干净克隆门禁、独立科学模型、现有回归状态清单、伪造满分和错误实现对照。证据在 `runs/evidence/v3/controls` |
| 任务完全离线 | 依赖已按哈希离线安装。RLE 在请求 no-network 时仍可无缓存下载公开 wheel，现有环境未满足严格断网验收。[独立复核](../../runs/evidence/v3/diagnostics/offline-boundary/) |
| 真实模型同条件试做 | GPT、ds1017 和 Ernie 的模型身份、终端行动、提交、token、耗时和结果按运行版本保存；基础设施异常单列 |
| 正文和附录 | `REPORT.md`、LaTeX/PDF、[流程图](../../report/WORKFLOW.md)、[轨迹分析](../../ANALYSIS-V3.md) |
| 完整可追溯的开发历史 | 独立 V3 分支的阶段提交保留；原 V1/V2 与接管时可取得的历史装入独立 bundle，委托要求排除的更早历史未恢复 |
| 新克隆和交付 | 新克隆运行门禁；Git bundle、完整项目压缩包和依赖存档分别校验 |
