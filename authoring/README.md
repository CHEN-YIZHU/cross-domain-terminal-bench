# 当前两题的构建代码

[合成 workflow](WORKFLOW.md) · [软件题来源](../research/peer-reference/SELECTION.md) · [科学独立验证](../research/nicer-joint/ARCHIVE-VALIDATION.md)

## 软件工程

[compose_reference.py](fsspec/compose_reference.py) 在自有隔离 checkout 中逐项应用参考修复，进行三方文本合并并记录冲突。[reference-golds.tgz](fsspec/reference-golds.tgz) 保存固定输入补丁，[combined-compatibility.patch](fsspec/combined-compatibility.patch) 处理组合后的公开接口交互，[reference-composition.json](fsspec/reference-composition.json) 记录合并与验证依据。

输入是由真实仓库历史缺陷构建工具产生的现有题包。上游 commit、生成快照和输入哈希分别记录。当前参考解通过普通候选提交路径验证。通用源码参考保留在 tools/reference_pipeline，共享源目录保持原样。

## 科学计算

[prepare_dataset.py](nicer/prepare_dataset.py) 提取保留原始时间和 GTI 的真实观测子集。[inspect_products.py](nicer/inspect_products.py) 核对 FITS 身份、哈希和轨道覆盖。[build_archive_task.py](nicer/build_archive_task.py) 校验真实输入并构建任务包，[calibrate_archive.py](nicer/calibrate_archive.py) 完成科学标定，[audit_phase_modes.py](nicer/audit_phase_modes.py) 审查相位混叠。

[fetch_prospective.py](nicer/fetch_prospective.py) 获取预注册的新观测，[validate_prospective.py](nicer/validate_prospective.py) 使用冻结训练参数作独立审计。离线审计子集及数据回执随源码保留。

任务运行和控制入口统一为 `./run.sh`。两张任务流程图由 [render_workflows.py](render_workflows.py) 从 workflow 原文导出。
