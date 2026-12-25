# 交付快照与运行状态

该仓库保存当前两道任务、构建代码、运行器和可核对实验记录。GitHub 按委托公开。

- tasks 仅包含 fsspec-repository-repair 和 nicer-archive-timing。
- fsspec 的普通候选参考补丁已在独立 verifier 两次得到 1 分：完全修复 99/99，F2P 434/434，逐缺陷 P2P 601/601，当前隐藏测试包 178 个文件经 SHA-256 核对。本题所有控制已通过，包含白卷、标记伪造、reward 伪造、测试框架篡改及不完整修复对照。
- NICER 四次有效记录已完结：GPT 为 1、1（均 75/75），deepseek-v4.1-flash-1017 为 1（75/75）、0（67/75）；耗时分别为 7.92、5.84、105.72、127.06 分钟。
- fsspec 的简化系统提示批次已按Agent 配置 切换请求停止。该批 GPT 首条正常完成：0.1717、17/99、F2P 99/434、原生 P2P 1808/1808、逐缺陷 P2P 601/601，作答 816.336 秒。Agent 配置 的正式对比单独归档。环境受影响批次的成绩与轨迹已从交付树移除。
- fsspec Agent 配置 首条 GPT 正常完成：0.0303、3/99、F2P 4/434、原生 P2P 1808/1808、逐缺陷 P2P 601/601，32 步，作答 768.081 秒。其余重复在运行。
- 当前是可审阅快照；完整审计 17 组、19 次执行通过；全新 clone 的默认 run.sh 验收 10 组、12 次执行通过，回执均在 runs 中。

实时试做目录与逐次状态见 [runs/evidence](runs/evidence/README.md)。报告正文仅收录已验证的设计和实验结果。

统一入口为根目录 `./run.sh`，实现与 Agent 配置位于 `harness/`；配置模型后同一入口依次执行控制验证与真实试做。13 项入口和Agent 配置 回归检查通过，日志见 runs/evidence/full-yaml。

软件题的 deepseek-v4.1-flash-1017 第二次已改为独立并行作业，调度回执见 runs/evidence/model-runs/PARALLEL-SAMPLING.json。两题各四次目标试做按模型与次序分别展开，完成状态见 runs/evidence/model-runs/index.json。

GPT 第 2 次首次尝试 XCMJ6ru 已因响应流异常单列，独立补采作业已启动；原始轨迹、候选补丁和 verifier 快照随 attempts 目录保留。
