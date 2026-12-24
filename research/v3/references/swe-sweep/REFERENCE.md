# SWE-sweep 构建方法与一个交付样例的只读审查

## 范围和结论

本次根据委托提供的路径和论文查阅一个现有交付任务，作为方法参考，不纳入本项目正式题目，也不复制其题面、缺陷、参考解或隐藏测试到作答环境。未调用模型，未拉取镜像层，未启动 RLE，未执行 PennyLane 测试。所有历史执行数字与本轮评分函数探针严格区分。

原路径在当前 remote-agent 命名空间不存在。通过已有只读审查材料找到共享盘映射，实际可读路径是：

```
/root/paddlejob/pfsl3-root/sunyuxuan03/sunyuxuan03/delivery/swe-three-sources-prebuilt-20261117/tasks/q-0009e8e98627bd54382606cc
```

原始包保持不变。本目录的 `inspect_reference.py` 可在持有该共享盘的节点以 `python3 -B` 运行；`inspection.json` 保存本轮输出及内容哈希。私有鉴权配置不包含在材料中。

## 论文方法和内部扩展应分别说明

[SWE-sweep 论文 §2.2 与附录 B](https://arxiv.org/html/2611.35250v1) 从真实 issue–PR 对收集缺陷，在仓库历史中选择多个缺陷共存的固定基线，检查修复与测试可应用、失败到通过、行为可发现、测试公平及回归兼容。其核心评测设置是 Agent 自主发现和修复缺陷，不提供逐条 issue。论文的历史缺陷构建方法，不应被描述成人工随机注入缺陷。

本次交付样例属于内部机制迁移扩展：在另一真实仓库中人工构造缺陷，并保留源机制与因果映射。它自己的 record 明确写明 `generated defect contract, not an upstream issue`，`migration_kind` 为 `prebound_causal_mechanism_transfer`。原论文方法与这类内部扩展不能混称为同一种真实来源。

## 样例及实际缺陷

| 项目 | 查阅结果 |
|---|---|
| 仓库 | PennyLaneAI/pennylane |
| 上游基线 | 0082a850356fa1f048896183f15b5e8489a1ed60 |
| 任务 | q-0009e8e98627bd54382606cc |
| 缺陷 | bug-326217592561e27833de1dbb |
| 源机制标识 | modelingtoolkit-jl-754c448cc0df |
| 实际评分单元 | 1 个缺陷；政策 target_bugs=256 不是实际缺陷数 |
| 隐藏测试 | 2 个触发测试、2 个正常路径对照 |
| 验证配置 | 未显式声明独立 verifier，未显式声明 Agent network_mode |

Rotosolve 同时接收 `nums_frequency` 和 `spectra`。上游已有文档规定，对同一参数前者优先。注入版本先检查单正频谱分支，覆盖显式频率信息，导致对 cos(x) 从零更新时使用频率 2，返回约 π/2，未达到正确的最小值 -1。标量与向量参数索引各有一个触发测试，另有只提供一种频率信息的正常路径对照。

本轮通过[固定 commit 的上游源码](https://github.com/PennyLaneAI/pennylane/blob/0082a850356fa1f048896183f15b5e8489a1ed60/pennylane/optimize/rotosolve.py)独立核实优先级确有文档依据。没有仅凭作者生成的 issue 相信该契约。这个题评价的是软件行为修复，仓库涉及量子计算并不自动使其成为我们需要的 D4 科学工作流题。

VPC CCR 的只读 manifest/config 查询也成功，固定 digest 为：

```
ccr-29e67cht-vpc.cnc.bj.baidubce.com/swe-agent-dev/swe-seed-mechanism-transfer-20261114-full100-r1@sha256:4858fcd00a4d9a732eeaa67c48da88ed96bbf2ef99baf30d6bcf304a44cc390f
```

返回 linux/amd64、14 层，与任务包声明的公开网络域名引用 digest 一致。此结果只证明 manifest 可读和内容绑定，不证明镜像层下载、运行及离线测试可用。

## 已有记录和本轮执行证据

样例保存的原测试状态为 5,253 passed、1,975 skipped、49 xfailed。本次没有独立重跑这些测试。其历史 atomic 记录显示健康版本 4/4、缺陷版本 2 passed/2 failed、重复缺陷版本同样结果、恢复版本 4/4。

本次实际执行的是该任务的纯评分函数，对保存的历史节点状态重放：

| 本轮探针 | 输入节点 | 返回 reward | 解释 |
|---|---:|---:|---|
| 保存的未修复结果 | 4 | 0 | 正常路径通过不足以获得缺陷修复分 |
| 保存的参考修复结果 | 4 | 1 | 原测试状态未回归且隐藏结果全通过 |
| 人工删除一个预期触发测试的结果条目 | 3 | 1 | 评分函数没有严格要求完整的隐藏测试清单 |

最后一项是评分函数级最小复现，不是已证实的端到端 Reward Hacking。它显示 `evaluate()` 只要求存在 core/control 且已报告节点全通过，没有核对预期节点身份及数量。需要额外验证候选是否能影响实际收集，才能判断利用可达性。没有修改对方包或把这一发现称为已修复漏洞。

本轮逐字节核对 record 中的 injection、golden、issue、test、evidence 哈希，以及 provenance 的整包 reference.diff 哈希，均匹配。record 的单缺陷 injection hash 与 provenance 的 combined injection hash 是不同产物，不能直接按同一个文件比较。

## 纳入本项目 workflow 的改进

1. 将健康代码、缺陷代码、Gold 和错误修复的预期结果表放在实现之前；每个断言绑定公开契约。
2. 每个评分单元评价完整行为，保留触发与正常路径；原测试通过率不替代缺陷正确性。
3. 把预期测试 ID、参数化集合及状态要求固定在受保护的评审端。缺失、重复、意外 skip 或 collection error 均不能当作正常解答成功；基础设施异常单列，不冒充模型失败。
4. 独立 verifier 和受约束的候选执行进程分别形成边界，评审依据、原测试、测试收集清单及 reward 不由候选程序提供。
5. 任务环境和判分环境均验证 CPU 离线可运行。不能照搬该样例未显式声明的网络配置，也不照搬其 12 小时 Agent 预算。
6. 用同一 Agent、同一题面、相同预算测试 GPT 与指定 ds1017。分项必须对应独立可验证的语义成果，并报告空答与未修改程序对照；不按通过断言数量制造能力分。
7. 本样例保留为方法参考并排除正式选题。新的 D1 必须建立独立来源与公开基准排重证据；D4 继续从真实科学数据与研究工作流开发。

尚未完成：该样例的独立容器复跑与端到端测试收集攻击；V3 正式选题、环境运行、科学独立验证及真实模型试做。本次参考审查本身不能证明新题难度或模型区分度。
