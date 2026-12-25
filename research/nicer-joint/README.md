# NICER 目录审查与多观测计时

当前选定题使用 11 份真实产品，包含四次训练观测的事件与轨道、两份异日轨道及一份重复下载。训练观测为 1013010101、1013010102、1013010105、1013010107。Agent 完成身份识别、去重、覆盖检查、GTI 与窗口筛选，再联合估计频率和漂移，产出折叠计数、相量与相位曝光。

三个公开配置共核对 75 项成果。8 月 7 日观测 1013010103 作为参数拟合之外的开发验证数据，已参与作者标定。新增 1013010106 按预注册另作科学审计，使用冻结训练参数。

- [合成 workflow](../../authoring/WORKFLOW.md)
- [产品清单](product-inventory.json)
- [升级的科学依据](UPGRADE-PROPOSAL.md)
- [独立验证、手工边界与控制结果](ARCHIVE-VALIDATION.md)
- [当前模型逐次结果](../../runs/evidence/evaluation-status/latest-verified.json)
- [预注册新观测](PROSPECTIVE-0106.json)
- [独立新观测结果](0106-prospective-results.json)

作者代码、公开输入构建与模型入口分别见 authoring/nicer、harness.nicer_archive 和 harness.nicer_archive_eval。
