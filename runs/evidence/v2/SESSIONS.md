# V2 逐次交付

每行一次独立会话。ID 链接到轨迹、候选包及判分日志所在目录。首过轮次只统计终端命令结束时实际观察到的提交包。回退指曾经全过，后续快照又有失败。过程指标不计入正式成绩。用量和有重叠的分项详见 [原始索引](trials.jsonl)。

## 探索 · S1

| 模型 | ID | 正式 | 逐例通过 | 轮次 | 工具调用 | 包变更 | 首过轮次 | 回退 | Agent 秒 | 停止 |
|---|---|---:|---:|---:|---:|---:|---:|---|---:|---|
| GPT | [kz5gfPW](20261224T042701582715Z/evaluated/notebook-rebase__kz5gfPW/) | 1 | 157/157 | 6 | 5 | 2 | 5 | 否 | 95.0 | end_turn |
| GPT | [pQGesPx](20261224T042701582715Z/evaluated/notebook-rebase__pQGesPx/) | 1 | 157/157 | 6 | 5 | 1 | 3 | 否 | 78.8 | end_turn |
| DeepSeek 1214 | [5gJcSc5](20261224T042701753441Z/evaluated/notebook-rebase__5gJcSc5/) | 0 | 7/157 | 3 | 5 | 0 | — | — | 427.6 | max_tokens |
| DeepSeek 1214 | [bHhBre8](20261224T042701753441Z/evaluated/notebook-rebase__bHhBre8/) | 1 | 157/157 | 62 | 64 | 12 | 46 | 否 | 1367.4 | end_turn |

## 探索 · F1

| 模型 | ID | 正式 | 逐例通过 | 轮次 | 工具调用 | 包变更 | 首过轮次 | 回退 | Agent 秒 | 停止 |
|---|---|---:|---:|---:|---:|---:|---:|---|---:|---|
| GPT | [B57RmBs](20261224T042701582715Z/evaluated/settlement-desk__B57RmBs/) | 1 | 49/49 | 6 | 5 | 2 | 3 | 否 | 97.3 | end_turn |
| GPT | [ah2RHtL](20261224T042701582715Z/evaluated/settlement-desk__ah2RHtL/) | 1 | 49/49 | 6 | 5 | 1 | 3 | 否 | 85.4 | end_turn |
| DeepSeek 1214 | [mPBo7g9](20261224T042701753441Z/evaluated/settlement-desk__mPBo7g9/) | 1 | 49/49 | 51 | 52 | 4 | 8 | 否 | 1249.6 | end_turn |
| DeepSeek 1214 | [vjqhZsB](20261224T042701753441Z/evaluated/settlement-desk__vjqhZsB/) | 1 | 49/49 | 58 | 59 | 13 | 12 | 是 | 1788.3 | end_turn |

## 1214 确认 · S1

| 模型 | ID | 正式 | 逐例通过 | 轮次 | 工具调用 | 包变更 | 首过轮次 | 回退 | Agent 秒 | 停止 |
|---|---|---:|---:|---:|---:|---:|---:|---|---:|---|
| GPT | [EyFWM8E](20261224T045937156067Z/evaluated/notebook-rebase__EyFWM8E/) | 1 | 157/157 | 6 | 5 | 1 | 3 | 否 | 79.9 | end_turn |
| GPT | [XEYWjne](20261224T045937156067Z/evaluated/notebook-rebase__XEYWjne/) | 1 | 157/157 | 6 | 5 | 1 | 4 | 否 | 66.2 | end_turn |
| GPT | [f253ytw](20261224T045937156067Z/evaluated/notebook-rebase__f253ytw/) | 0 | 156/157 | 6 | 5 | 1 | — | — | 94.6 | end_turn |
| GPT | [kQ9x42V](20261224T045937156067Z/evaluated/notebook-rebase__kQ9x42V/) | 1 | 157/157 | 5 | 4 | 1 | 3 | 否 | 83.9 | end_turn |
| GPT | [sQhsTk3](20261224T045937156067Z/evaluated/notebook-rebase__sQhsTk3/) | 1 | 157/157 | 7 | 6 | 1 | 5 | 否 | 97.5 | end_turn |
| DeepSeek 1214 | [Py8rG8Q](20261224T045937114348Z/evaluated/notebook-rebase__Py8rG8Q/) | 0 | 156/157 | 56 | 56 | 9 | 43 | 是 | 1037.8 | end_turn |
| DeepSeek 1214 | [aK9EuoA](20261224T045937114348Z/evaluated/notebook-rebase__aK9EuoA/) | 1 | 157/157 | 64 | 65 | 11 | 4 | 是 | 1157.9 | turn_limit |
| DeepSeek 1214 | [nJ6RCfp](20261224T045937114348Z/evaluated/notebook-rebase__nJ6RCfp/) | 0 | 156/157 | 49 | 50 | 13 | — | — | 1181.3 | end_turn |
| DeepSeek 1214 | [okgY93r](20261224T045937114348Z/evaluated/notebook-rebase__okgY93r/) | 1 | 157/157 | 21 | 22 | 2 | 3 | 否 | 617.5 | end_turn |
| DeepSeek 1214 | [vLDSwhU](20261224T045937114348Z/evaluated/notebook-rebase__vLDSwhU/) | 1 | 157/157 | 61 | 62 | 6 | 3 | 是 | 1306.1 | end_turn |

## 1214 确认 · F1

| 模型 | ID | 正式 | 逐例通过 | 轮次 | 工具调用 | 包变更 | 首过轮次 | 回退 | Agent 秒 | 停止 |
|---|---|---:|---:|---:|---:|---:|---:|---|---:|---|
| GPT | [5GuUnxC](20261224T045937156067Z/evaluated/settlement-desk__5GuUnxC/) | 1 | 49/49 | 6 | 5 | 1 | 3 | 否 | 100.8 | end_turn |
| GPT | [63uBLRG](20261224T045937156067Z/evaluated/settlement-desk__63uBLRG/) | 1 | 49/49 | 6 | 5 | 2 | 3 | 否 | 94.4 | end_turn |
| GPT | [8fvbU9c](20261224T045937156067Z/evaluated/settlement-desk__8fvbU9c/) | 1 | 49/49 | 6 | 5 | 2 | 3 | 否 | 90.8 | end_turn |
| GPT | [WeFRavr](20261224T045937156067Z/evaluated/settlement-desk__WeFRavr/) | 1 | 49/49 | 6 | 5 | 2 | 3 | 否 | 86.2 | end_turn |
| GPT | [k8bgVYw](20261224T045937156067Z/evaluated/settlement-desk__k8bgVYw/) | 1 | 49/49 | 6 | 5 | 2 | 3 | 否 | 90.3 | end_turn |
| DeepSeek 1214 | [5LyJprx](20261224T045937114348Z/evaluated/settlement-desk__5LyJprx/) | 1 | 49/49 | 64 | 64 | 16 | 25 | 是 | 1470.1 | turn_limit |
| DeepSeek 1214 | [Lf7RgVZ](20261224T045937114348Z/evaluated/settlement-desk__Lf7RgVZ/) | 1 | 49/49 | 64 | 66 | 14 | 14 | 否 | 1316.4 | turn_limit |
| DeepSeek 1214 | [TKwctXv](20261224T045937114348Z/evaluated/settlement-desk__TKwctXv/) | 无效 | 49/49 | 63 | 65 | 14 | 22 | 否 | 1800.0 | AgentTimeoutError |
| DeepSeek 1214 | [TyyLwG8](20261224T045937114348Z/evaluated/settlement-desk__TyyLwG8/) | 1 | 49/49 | 64 | 66 | 18 | 40 | 否 | 859.9 | turn_limit |
| DeepSeek 1214 | [o5Bfq8G](20261224T045937114348Z/evaluated/settlement-desk__o5Bfq8G/) | 1 | 49/49 | 64 | 65 | 15 | 30 | 是 | 1042.8 | turn_limit |

## ds1017 指定版本复测 · S1

| 模型 | ID | 正式 | 逐例通过 | 轮次 | 工具调用 | 包变更 | 首过轮次 | 回退 | Agent 秒 | 停止 |
|---|---|---:|---:|---:|---:|---:|---:|---|---:|---|
| GPT | [MZYCYgA](20261224T062331605091Z/evaluated/notebook-rebase__MZYCYgA/) | 1 | 157/157 | 7 | 6 | 1 | 4 | 否 | 83.2 | end_turn |
| GPT | [SsRJgoP](20261224T062331605091Z/evaluated/notebook-rebase__SsRJgoP/) | 1 | 157/157 | 6 | 5 | 2 | 5 | 否 | 78.6 | end_turn |
| GPT | [VGcuxss](20261224T062331605091Z/evaluated/notebook-rebase__VGcuxss/) | 1 | 157/157 | 6 | 5 | 2 | 5 | 否 | 119.4 | end_turn |
| GPT | [ykQaaPb](20261224T062331605091Z/evaluated/notebook-rebase__ykQaaPb/) | 1 | 157/157 | 7 | 6 | 2 | 6 | 否 | 91.8 | end_turn |
| GPT | [zMNrWXv](20261224T062331605091Z/evaluated/notebook-rebase__zMNrWXv/) | 0 | 156/157 | 5 | 4 | 1 | — | — | 79.5 | end_turn |
| DeepSeek ds1017 | [2kY93Qv](20261224T062331698356Z/evaluated/notebook-rebase__2kY93Qv/) | 1 | 157/157 | 64 | 66 | 15 | 30 | 是 | 1764.8 | turn_limit |
| DeepSeek ds1017 | [48nmkoz](20261224T062331698356Z/evaluated/notebook-rebase__48nmkoz/) | 无效 | 157/157 | 57 | 60 | 9 | 36 | 否 | 1800.0 | AgentTimeoutError |
| DeepSeek ds1017 | [dGnJr3A](20261224T062331698356Z/evaluated/notebook-rebase__dGnJr3A/) | 1 | 157/157 | 64 | 66 | 13 | 20 | 是 | 1783.4 | turn_limit |
| DeepSeek ds1017 | [kfi37TR](20261224T062331698356Z/evaluated/notebook-rebase__kfi37TR/) | 0 | 116/157 | 56 | 57 | 5 | — | — | 1072.4 | end_turn |
| DeepSeek ds1017 | [zgdMtXv](20261224T062331698356Z/evaluated/notebook-rebase__zgdMtXv/) | 1 | 157/157 | 43 | 44 | 7 | 7 | 否 | 1367.4 | end_turn |

## ds1017 指定版本复测 · F1

| 模型 | ID | 正式 | 逐例通过 | 轮次 | 工具调用 | 包变更 | 首过轮次 | 回退 | Agent 秒 | 停止 |
|---|---|---:|---:|---:|---:|---:|---:|---|---:|---|
| GPT | [4oZ4haB](20261224T062331605091Z/evaluated/settlement-desk__4oZ4haB/) | 1 | 49/49 | 6 | 5 | 1 | 3 | 否 | 95.9 | end_turn |
| GPT | [5f4BSsR](20261224T062331605091Z/evaluated/settlement-desk__5f4BSsR/) | 1 | 49/49 | 7 | 6 | 2 | 3 | 否 | 115.1 | end_turn |
| GPT | [N7a2WuG](20261224T062331605091Z/evaluated/settlement-desk__N7a2WuG/) | 1 | 49/49 | 6 | 5 | 1 | 3 | 否 | 96.7 | end_turn |
| GPT | [XDN9JkB](20261224T062331605091Z/evaluated/settlement-desk__XDN9JkB/) | 1 | 49/49 | 7 | 6 | 1 | 3 | 否 | 96.3 | end_turn |
| GPT | [Xp2f5vC](20261224T062331605091Z/evaluated/settlement-desk__Xp2f5vC/) | 1 | 49/49 | 6 | 5 | 1 | 3 | 否 | 101.6 | end_turn |
| DeepSeek ds1017 | [bVc6hx7](20261224T062331698356Z/evaluated/settlement-desk__bVc6hx7/) | 1 | 49/49 | 64 | 64 | 11 | 7 | 是 | 1692.0 | turn_limit |
| DeepSeek ds1017 | [i3zZJiM](20261224T062331698356Z/evaluated/settlement-desk__i3zZJiM/) | 1 | 49/49 | 64 | 64 | 16 | 15 | 是 | 1446.1 | turn_limit |
| DeepSeek ds1017 | [pTj7ccN](20261224T062331698356Z/evaluated/settlement-desk__pTj7ccN/) | 无效 | 49/49 | 63 | 63 | 4 | 9 | 否 | 1800.0 | AgentTimeoutError |
| DeepSeek ds1017 | [xL325PB](20261224T062331698356Z/evaluated/settlement-desk__xL325PB/) | 无效 | 49/49 | 43 | 47 | 16 | 28 | 否 | 1800.0 | AgentTimeoutError |
| DeepSeek ds1017 | [xaP7cwi](20261224T062331698356Z/evaluated/settlement-desk__xaP7cwi/) | 1 | 49/49 | 64 | 64 | 10 | 35 | 是 | 1272.0 | turn_limit |
