# V2 设计记录

起点为 v1-baseline (229b3a7)。旧提交与旧证据独立冻结。V2 是两个原创模拟工作流，工作区及事故均为自建。使用 Codex 延续开发，保留 harness/messages_agent.py 中实际使用的提示与工具协议。

## 选题与来源

D1 处理编辑器异步诊断。[ProseMirror](https://prosemirror.net/docs/guide/#transform.rebasing) 中的版本间重映射说明了用户继续编辑的真实需求。旧版两模型各四次全通过，不能据此推断掌握不同历史版本。两份有意出错的实现通过原有 111 项，分别把同一单元当作一次授权、把相同写入的读取依赖合并丢失。新版要支持多个检查器在不同版本取证，保留已有客户端的默认版本 0。写入会影响共享视图，故按物理范围取得一致同意，保护读取直至提交。允许任意实现。排除人为延时与按文件名猜测。

D7 取材于 [Stripe 批次对账](https://docs.stripe.com/reports/payout-reconciliation) 和 [Adyen 收费、退款及准备金明细](https://docs.adyen.com/reporting/settlement-reconciliation/transaction-level/settlement-details-report/)。V1 的规范化输入绕过了对原始证据的重建。新版要求从多份 CSV 还原截至日当时可见的有效修订，交付逐笔可行归属和查证前安全额两张底稿，以及响应回单的计划。实际风险为提前采纳次日冲正、在多个匹配间多付或冻结确定金额。两问、同商户整批、截止规则和优化目标均为模拟合同。未获行业签审，不能解释为真实资金划拨建议。

## 生产与验收

借鉴 [Meta-Task](https://arxiv.org/abs/2607.27929) 的容器自验、[TB Science](https://github.com/harbor-framework/terminal-bench-science/blob/main/CONTRIBUTING.md) 的提案和评审，以及[任务难度审计](https://arxiv.org/abs/2609.26826) 的证据分类。仅借鉴方法。

1. 冻结公开契约、可运行事故与预期损失。不得强制文件修改路径或内部算法。
2. 参考解与判分器独立实现。S1 区间迁移对比逐字符历史，F1 CSV 还原与存款回溯对比生成底稿、反向批次枚举及独立位集算法。
3. 逐题五次 Oracle，空操作和伪造分数必须得零。检查错误变体、等价解、故障注入、隔离。出现实质缺陷先修订再试做。
4. 独立会话先探索后确认。保留所有结果，包括异常。小样本不作排名。官方只看行为正确性，分项和过程只用于解释。拒绝以压缩预算、猜格式或剔除成功样本调节难度。
5. 回放交付文件快照，检查意外通过、首个可观察失误与回归。最后独立克隆、解包、禁网验收。

实际执行的 [workflow 流程图](../REPORT.md#实际造题-workflow) 已纳入报告。每个节点对应阶段提交与证据，异常、无效会话和未交付均保留。ds1017 为后续指定模型复测，题面与测试冻结。
