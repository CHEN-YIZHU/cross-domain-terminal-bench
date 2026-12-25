# 来源与版本记录

本仓库保留 2026-12-25 的实际开发、修复和验收记录，清理此前的分支合并历史。提交的源码树、作者与日期保留，父提交哈希随历史整理变化，映射见 research/delivery-status/HISTORY.json。原始完整历史保存在本地 Git bundle 中。

软件题固定真实仓库 fsspec/filesystem_spec 的来源 commit、生成快照和容器 digest。联合参考修复、组合兼容性补丁、当前测试包哈希及复跑回执分别归档。来源与审查范围见 research/peer-reference/SELECTION.md。

科学题使用 NASA HEASARC 的真实 NICER 事件、轨道、GTI 和公开行星星历，保存来源、哈希、子集规则及独立科学核验。数据与脚本见 tasks/nicer-archive-timing、authoring/nicer 和 research/nicer-joint。

外部运行记录通过任务及运行器逐文件 SHA-256 关联当前源码。日志中的旧 Git SHA 用于标识其运行来源，原始历史可通过本地 bundle 查询。模型输入限于公开任务工作区，隐藏测试在独立环境执行。

当前报告统一为 REPORT.md，使用说明统一为 README.md。仓库保留当前有效模型记录和判分控制，环境受影响的旧模型成绩与轨迹已移出交付树。
