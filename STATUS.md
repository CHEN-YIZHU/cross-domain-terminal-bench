# 交付快照与运行状态

该仓库保存当前两道任务、构建代码、运行器和可核对实验记录。GitHub 维持私有可见性。

- tasks 仅包含 fsspec-repository-repair 和 nicer-archive-timing。
- fsspec 的普通候选参考补丁已在独立 verifier 两次得到 1 分：完全修复 99/99，F2P 434/434，逐缺陷 P2P 601/601，当前隐藏测试包 178 个文件经 SHA-256 核对。完整 run.sh 门禁的其他对照正在执行。
- NICER 已完成的有效模型记录为 GPT 两次与 ds1017 一次，三次均为 1、75/75；ds1017 第二次运行中。
- fsspec 新一轮模型试做在本题完整控制门禁通过后自动启动。环境受影响批次的成绩与轨迹已从交付树移除。
- 当前是可审阅快照；完整 run.sh 验收与最终 Git 干净克隆回执，以 runs 中实际日志为准。

实时试做目录与逐次状态见 [runs/evidence](runs/evidence/README.md)。报告正文仅收录已验证的设计和实验结果。
