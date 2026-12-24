# 证据索引

所有目录按 UTC 命名，公开的试做汇总见 [trials.jsonl](trials.jsonl)。绝对工程路径替换为 /project。这里的记录和参考解均不能挂入模型工作区。运行命令及适配器说明在 [实验配置](../../harness/EXPERIMENTS.md)。版本标记对应实际启动时的 checkout。导入前的标记是来源标识，不是本仓库可检出的提交。

| 目录 | 环境和模型 | S1 通过/有效 | F1 通过/有效 | 异常 |
|---|---|---|---|---|
| [1201](20261223T120101130629Z/summary.json) | 原附控制，98/42 | — | — | 0 |
| [1408](20261223T140804779512Z/summary.json) | devcpu 独立复现，98/42 | — | — | 0 |
| [1410](20261223T141057315912Z/summary.json) | 103/43，GPT，1.0 | — | — | 4 |
| [1414](20261223T141447561209Z/summary.json) | 103/43，GPT，1.1 | — | 1/1 | 3 |
| [1418](20261223T141835367701Z/summary.json) | 103/43，GPT，1.2 | 2/2 | 1/2 | 0 |
| [1431](20261223T143116338332Z/summary.json) | 103/43，Flash，1.2 | 0/2 | 0/1 | 1 |
| [1437](20261223T143723503044Z/summary.json) | 新仓库导入版 103/43，纯控制 | — | — | 0 |
| [1438](20261223T143856141366Z/summary.json) | 103/43，Flash，1.3，65,536 | 2/2 | 2/2 | 0 |
| [1441](20261223T144111308059Z/summary.json) | 111/43，GPT，1.3，仅重测 S1 | 2/2 | — | 0 |

每行另有 8 次控制。表内破折号表示未评估或没有有效答卷。GPT 为 gpt-6.1-sol，Flash 为 deepseek-v4.1-flash-1214，除单列外每轮请求 16,384。服务标识按 API 返回，不推定底层权重。失败批次保留整个目录，单条有效记录以 verifier 独立、无异常、奖励有效、磁盘和 Harbor 一致以及完整的观测链为准。agent-startup.json 是最初 CLI 启动失败。连接测试另列 checks/preflight.json 和 checks/probe-65k.log。

- [判分对照与手算](checks/README.md) 说明 98/42 到 103/43 的演进，last-extended.log 记录最终版扩展检查。s1-diff.log 和 s1-second-diff.log 是两份旧答卷在 111 场景下的反事实重放。
- [逐次分析](../../ANALYSIS.md) 对应 replay、exploratory 和 intermediate。终端自测不等于独立测量。中间版本和临时诊断副本不计分。
- 重新生成记录索引可运行 `./harness/check_evidence.sh | cmp - runs/evidence/trials.jsonl`。该命令仅核对证据，不会调用模型。summary 内各版本 task_files 来自对应版本源码，F1 在模型试验期间保持完全相同。
