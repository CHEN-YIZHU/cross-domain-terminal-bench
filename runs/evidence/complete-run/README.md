# 前轮完整的 ./run.sh 运行

最新交付验收见 [最终全新克隆验收](../final-acceptance/README.md)。本目录展开保存全新 Git clone 中默认 `./run.sh` 的全部已审查运行记录：10 组控制、12 次执行，入口退出码为 0。两题各两次 Oracle 均为 1，白卷均为 0。

- [summary.json](summary.json)：完整性、任务及运行器哈希、每组调用和逐次结果。
- 两个任务子目录：Harbor 配置、日志、轨迹、候选产物与 verifier 输出。
- `network-receipts/`：Agent 与独立 verifier 的网络状态回执。
- 来源提交、开始结束时间及原始压缩包哈希见 [acceptance.json](../clean-clone/acceptance.json)。该次验收对应记录中的冻结版本；本轮入口重排的 13 项回归另见 [测试日志](../full-yaml/unified-entry-tests.txt)。

模型原始 API 轨迹另存 [科学题](../nicer-archive-models/README.md) 与 [软件题](../full-yaml/README.md)。本目录只作为评审证据，不能挂载进候选 Agent 工作区。
