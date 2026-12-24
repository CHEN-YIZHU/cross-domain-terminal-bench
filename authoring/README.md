# 任务构建源码

正式交付题在 `../tasks/`，评审复跑用 `../run.sh`。本目录保留开发时使用的作者侧脚本与输入，以便核对构建步骤。原始材料准备、抓取上游 PR 和科学观测下载在单独的连接阶段完成。

## fsspec

使用 [Paperpipe 的授权副本](../tools/reference_pipeline/README.md) 收集真实上游 issue–PR、估计缺陷共存区间。按区间排名选择共同基线后，用 [systems_replay.py](fsspec/systems_replay.py) 分别复现修复前后行为，输出逐 PR 的 pytest 判分和计数。目录中的扫描投影包含实际候选、基线和 SZZ 区间，`patches/` 是回放所需的公开上游补丁。它们与正式题的独立 verifier 分开。

作者侧回放使用 macOS 沙箱和具备 pytest 依赖的 Python 3.12。在 `authoring/fsspec/` 下准备公开上游镜像 `repo.git`，再对相应候选顺序执行 `python3 systems_replay.py INDEX`。正式题的源归档、组合参考解和隐藏用例均固定在任务目录。[复现与判分](../research/fsspec-io/VALIDATION.md)

## NICER

[prepare_dataset.py](nicer/prepare_dataset.py) 对真实 NICER 文件做保持原生时钟和 GTI 的小型数据提取。[feasibility.py](nicer/feasibility.py) 用于观测组合、相干参数及留出残差的科学标定。数据来源、独立 PINT 对照、原始候选的任务快照和控制结果见[科学验证记录](../research/nicer-joint/README.md)。
