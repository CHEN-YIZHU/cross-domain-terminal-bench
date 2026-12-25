# 最终全新克隆验收

从完整 Git bundle 新建独立 clone 和 Python 3.12 venv，在授权 RLE 后端执行根目录原命令 `./run.sh`，入口退出码为 0。宿主依赖由离线 wheel 包安装；任务使用 CPU 和离线工作区，verifier 独立创建。该轮控制没有调用模型 API。

| 验收项 | 结果 |
|---|---|
| 完整默认运行 | 10 组、12 次执行，全部符合预期 |
| fsspec Oracle | 两次得 1；99/99 缺陷，F2P 434/434，逐缺陷 P2P 601/601，受保护原生 P2P 1808/1808 |
| NICER Oracle | 两次得 1；各 75/75 |
| 两题白卷 | 均为 0 |
| 软件错误对照 | 标记伪造、reward 伪造、框架篡改为 0；不完整修复低于满分 |
| 科学错误对照 | 均摊曝光为 0 |
| Harbor lint | 两题均返回空异常清单 |
| 源码完整性 | 任务及运行器哈希前后一致，clone 工作树保持干净 |
| 文档与模型日志 | README、REPORT 与八条有效原始 Trial 的成绩、用量、耗时一致 |
| 运行器回归 | 新 venv 中 23 项单元测试通过 |

[验收回执](acceptance.json) 固定实际执行的源码提交、开始与结束时间、退出码和归档哈希。[summary.json](summary.json) 给出逐次结果、任务与运行器文件哈希。验收后的交付增补仅涉及文档与证据，任务和运行器与受测提交逐文件相同。

[完整展开日志](expanded/) 含 Harbor 配置、原始控制轨迹、候选产物、独立 verifier 输出、网络回执、宿主版本、单元测试和文档一致性检查。也可校验后解开 [完整归档](controls-evidence.tgz)，逐文件哈希在 expanded/FILES-SHA256.json。凭据配置由宿主提供，不在交付内容中。

模型正式试做另见 [八次记录](../model-runs/README.md)；扩展漏洞审计另见 [17 组完整审计](../current-controls/summary.json)。
