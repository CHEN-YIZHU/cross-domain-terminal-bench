# 可复现实验设置

所有 ID 以本次运行的 UTC 目录名为准。Harbor 0.31.0，Linux amd64，namespace，固定的 Python 3.12.12 容器用户空间。任务端 CPU、禁网。独立 verifier，采样顺序由 Harbor 安排，每次重建 /app。宿主只提供 Messages 的独立会话。项目提示、工具 schema、观察序列和预算均在 messages_agent.py，曾用版本的原文在 runs/evidence/checks/versions。每条记录开头另有实际发出的 system、tools 和 instruction。预先接入自己的受信任服务，详见根目录 README。对话中没有其他题的材料。没有为创建者工具另编项目级 AGENTS.md 或 CLAUDE.md。

```bash
export BENCH_AGENT=harness.messages_agent:Terminal BENCH_CONCURRENCY=2 BENCH_REPEATS=2
# 历次独立执行。若服务不识别相同 ID，选择自己的模型并另行标记版本。
BENCH_MODEL=gpt-6.1-sol ./run.sh
BENCH_MODEL=deepseek-v4.1-flash-1214 ./run.sh
BENCH_MODEL=deepseek-v4.1-flash-1214 BENCH_MAX_TOKENS=65536 ./run.sh
BENCH_MODEL=gpt-6.1-sol BENCH_EVAL_TASK=notebook-rebase ./run.sh
```

上面是当前代码的等价调用。精确还原 103 场景的旧版题目请在独立副本检出 4c19b92。适配器 1.0 使用非流式，1.1 开始按 SSE 收集，1.2 修正重复索引，1.3 允许改变请求上限并记录异常终止原因。每一轮都要有完整 stop 元数据和参数才能执行工具。内部服务不保证版本、采样和计算缓存完全稳定，未指定 temperature 或 seed。不要把请求上限等同于服务回报的 token。真实试做有随机性，控制实验用固定输入。

每条 observable.jsonl 按时间保存公开消息、命令、stdout/stderr、退出码、/app 初始文件及命令结束后的可见文件变化、最终回合和用量。超过 1 MiB 的单个文件只记大小。/tmp 和命令内部的中间写入依赖命令文本，不做全盘快照。异常流尽可能保留已接收内容。没有保存内部推理、认证头、服务地址或账户信息。预检、传输失败及候选重放都不作为额外有效答卷。原始作答及成本以每次实际服务返回为准。

## S1 等预算比较

分项及样本口径在模型试做前锁定。S1 的题面、任务镜像和正式 verifier 沿用常规流程。以不同目录启动两个 job，使任务文件、模型可见系统提示、工具与请求配置相同。在各自已配置授权服务的 shell 中运行下面命令，把 `BENCH_MODEL` 分别设为 `gpt-6.1-sol` 和 `deepseek-v4.1-flash-1214`。

```bash
BENCH_AGENT=harness.messages_agent:Terminal BENCH_EVAL_TASK=notebook-rebase \
BENCH_MODEL="$REVIEW_MODEL" BENCH_REPEATS=4 BENCH_CONCURRENCY=2 \
BENCH_MAX_TOKENS=65536 ./run.sh
```

每次试做最多 64 轮和 1,800 秒。单条终端命令限 120 秒。65,536 是每个模型响应的请求上限，服务有自己的计量方式。官方 reward 为二元值，六组逐例诊断用于解释得分。冲突重试切片和部分分组重叠。详细分组及纳入条件见 [预登记配置](s1_scorecard.json)。已有确定性、隔离、Oracle 和 NOP 检查仍在每组 Harbor job 中运行。

在固定用户空间下，用各有效 trial 的 `artifacts/app` 运行 `./harness/recheck.sh notebook-rebase "$candidate" --review`。将其 JSONL 输出保存为以完整 trial 名命名的文件，再执行 `python3 -ISB harness/score_s1.py --replays REPLAY_DIR RUN_A RUN_B`。预登记分组可用 `python3 -ISB harness/score_s1.py --group-sizes` 单独核对。
