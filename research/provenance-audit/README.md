# 公开任务重叠核对

本轮记录三份官方公开目录的固定提交，原始路径清单见 [public-inventories.json](public-inventories.json)。这是限定范围的目录与相近任务核对，不能代替对所有公开基准的穷尽检索。

| 官方来源 | 本轮观察 | 与交付任务的关系 |
|---|---|---|
| [SWE-sweep](https://github.com/facebookresearch/swe-sweep/tree/3cd65a2d8dd9275da8ec24963aa807ebff9243f2/tasks) | 100 道仓库任务的目录不含 fsspec；pulsar 对应 Apache Pulsar 软件仓库 | 采用其开放式缺陷发现方法；当前 fsspec 题包来自内部生成产物 |
| [Terminal-Bench](https://github.com/laude-institute/terminal-bench/tree/d28711d0da2675d0bb1d56de45ae5df6082438a3/original-tasks/swe-bench-fsspec) | 有一道相同上游仓库的旧任务，要求补充 DirFileSystem.open_async，基线为 b842cf4cc7e4e22caa3110157cec9b4959582993 | 本题作答基线 c0930bfe 已存在该委托方法；联合参考补丁也未修改此方法。当前需求是多模块缺陷发现与兼容修复，未移植该旧题题面或解法 |
| [Terminal-Bench-Science](https://github.com/harbor-framework/terminal-bench-science/tree/fc419feb6495613b40b4b8c7049ab93ca58087e0) | 目录路径未匹配 NICER、Crab 或 pulsar 任务 | 科学题数据直接来自 NASA 归档，产品审查、四观测配置、参考分析和交叉判分由本项目组织 |

相近软件题核对使用官方 task.yaml、Dockerfile、solution.sh 的公开内容。上述原题文件没有复制进交付仓库。当前基线已有 open_async 的证据来自软件题首次 DeepSeek 轨迹第 1047 次命令，完整源码输出见 runs/evidence 中的原始轨迹；当前联合补丁位于 tasks/fsspec-repository-repair/solution/reference.patch。

[构建方法参考论文](https://arxiv.org/html/2611.35250v1) 与本题生成产物分别记录。本次独立工作包括联合参考修复兼容、判分加固、CPU 离线环境与独立 verifier、控制实验和同预算真实试做；99 个缺陷的生成归属沿用已有流水线材料。
