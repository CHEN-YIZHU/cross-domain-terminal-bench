# Inkbook 和 Settlement Desk · V2

Harbor 0.31.0，D1 软件工程与 D7 金融及商业。CPU 离线工作区，独立判分环境。正式 reward 为 0 或 1。

|任务|交付|判据|
|---|---|---|
|[notebook-rebase](tasks/notebook-rebase/instruction.md)|修复 /app/inkbook 包|逐字符追踪每个版本上的授权、依赖与最终字节|
|[settlement-desk](tasks/settlement-desk/instruction.md)|交付 /app/desk 包|按截至日重建原始账目，检查全局归属、全部回单和保底|

先读 [REPORT](REPORT.md)、[设计](research/DESIGN.md)、[验收依据与手算](research/MATRIX.md)、[预登记](research/EXPERIMENT.md) 和 [试做分析](ANALYSIS.md)。两道题各有完整 Harbor 目录。**只让被测 Agent 看题面及其 environment/app。** 复跑时勿挂载整个仓库。默认命令不调用付费服务。

V1 基线在标签 v1-baseline（229b3a7）。V1 文档镜像保留在 research/v1，文件内部相对路径按历史仓库根目录理解。复跑旧任务、旧分析脚本或对照原始报告，请在另一目录检出该标签。根目录 tasks 永远只有当版两题。

## 快速复现

需要 Linux、Git、Bash 和 CPython 3.12（含 venv 与 pip）。CPU 即可。推荐至少两个 CPU 核，4 GiB 内存和 3 GiB 可用空间。macOS 可在 Linux 开发机或 Linux 虚拟机中运行。两个任务都禁用网络，不依赖 GPU、云存储、在线数据或秘密测试服务。

### 路径 A · 本次实测的 Linux amd64 离线环境

Linux 需允许非特权 user、network、PID、IPC、UTS namespace，并提供 `bwrap`、`unshare`、`sha256sum` 和 seccomp-BPF。附带的独立依赖包只适用于常见 glibc x86-64 Linux 和 CPython 3.12。将两个压缩包放在同一目录。宿主 CPython 3.12、Git 与 Bubblewrap 需提前装好并在 PATH 上，依赖包不含宿主软件。实测宿主 CPython 3.12.16，任务内为 3.12.12。不要在 macOS 直接解开 Linux 镜像层。

```bash
# 在交付目录中，二选一。也可 git clone cross-domain-harbor.bundle cross-domain-harbor
tar -xzf cross-domain-harbor.tar.gz
cd cross-domain-harbor
tar -xzf ../harbor-offline-linux-amd64.tar.gz
./run.sh
```

离线依赖包 SHA-256 为 `cd56c3446333e53b118b096ce86d7601be0a074427621d28fceab4a6d30255db`。这是根据仓库内锁定的全部 119 个内容摘要恢复的依赖包。原作者旧压缩包未在本机找到，外层压缩文件校验值会不同。它提供 `vendor/wheels` 和 `vendor/oci`。脚本校验 115 个 wheel 和四个镜像层，在本地准备 `.venv`，并用 Harbor 的自定义环境接口创建独立文件系统、无网执行空间和全新判分环境。这个后端只接受仓库的固定 Dockerfile，重现其基础用户空间、环境、工作目录和 COPY 操作。它没有运行 Docker 守护进程，也没有实施 Docker cgroup 配额。提交代码仍受单独的进程资源限制。不要把它用于未受信任的其他任务定义。

### 路径 B · 标准 Docker

宿主需有 Docker Engine 和 Compose v2，且允许容器内收紧 seccomp 策略。首次联网准备依赖后可以离线运行。使用现成 Harbor 和已缓存的固定镜像时可跳过第一行。

```bash
BENCH_BACKEND=docker ./harness/bootstrap.sh --online
BENCH_BACKEND=docker ./run.sh
```

Dockerfile 固定到官方多架构 Python 3.12.12 镜像摘要。Docker 构建只复制 app 文件。镜像构建上下文限于 environment。没有 Docker 但允许一次联网准备时，可用 `BENCH_BACKEND=namespace ./harness/bootstrap.sh --online` 准备锁定的 amd64 镜像层。

若当前 shell 继承了 BENCH_AGENT 或 BENCH_MODEL，做离线验收前先执行 `unset BENCH_AGENT BENCH_MODEL BENCH_EVAL_TASK`。默认后端优先使用随包的 OCI 层，其次选择可用的 Docker，最后使用 namespace 加宿主 `/usr/bin/python3`（需至少 3.12，结果会标记为 system-python）。正式评审优先使用固定镜像。启动失败应修复环境或切换受支持的后端。脚本不会关闭过滤器，也不会改用宿主进程直接执行候选代码。

## ./run.sh 的执行顺序

1. 检查 Harbor 版本与每个任务的 lint 结果。逐文件记录测试版本摘要。
2. 运行独立反例与正例检查，验证两题的隔离代码一致。
3. 通过实际 Harbor job 启动每题五次 Oracle、一次 NOP、一次写入假满分的负对照。校验预期分数、`reward_valid`、独立 verifier、试验次数和退出状态。任意基础设施异常都会单独标记并使汇总命令失败。
4. 如指定 `BENCH_AGENT`，再执行每题至少两次全新试做。模型正常作答得 0 分是有效数据。没有设置该变量时只报告验收结果。
5. 原始日志、提交文件、试验结果和 `summary.json` 放在 `runs/<UTC时间>/`。有意义的零分与运行异常分开记录。不要把包含私密日志的整份工作目录直接提交。

## 评审方接入

使用已有凭据管理系统配置模型服务。离线环境下选择宿主侧 Agent，通过 Harbor 的环境 API 在沙箱里执行操作。模型推理服务与无网任务容器分离。若要求宿主也完全断网，需要预先就绪的本地模型服务。下面的变量指向评审选择的模型，需要可用的实际模型标识与相应授权。

```bash
BENCH_AGENT=terminus-2 BENCH_MODEL="${REVIEW_MODEL:?set a served model ID}" BENCH_REPEATS=2 ./run.sh
```

自定义 Agent 可以设 `BENCH_AGENT='review_agent:ReviewAgent'`，将对应模块安装在 Harbor 的 Python 环境中或放入 `PYTHONPATH`。命令行底层使用 `harbor run -p tasks -a <agent> -m <model> -k 2`。`BENCH_CONCURRENCY` 默认 2，资源紧张时可设 1。自定义 Agent 必须是受信任的评审端程序，只向模型展示 instruction 和容器内的公开工作区。任何需要在线安装的容器内客户端都要先解决离线依赖。模型名、服务费、版本和预算以评审端真实记录为准。

### 复现实测的单终端 Agent

使用受信任的宿主侧 Messages 兼容服务，须支持工具调用、SSE、用量统计及原样返回模型 ID。预先在当前 shell 配好 `ANTHROPIC_BASE_URL`（不含 /v1/messages）和 `ANTHROPIC_API_KEY`。如密钥来自其他现有环境变量，可把 `BENCH_KEY_ENV` 设为该变量的名称。只有连接到该凭据对应的授权服务时才应传入它。可选的 `ANTHROPIC_CUSTOM_HEADERS` 必须与目标服务匹配。命令不包含私有地址和凭据。

```bash
BENCH_AGENT=harness.messages_agent:Terminal BENCH_MODEL="${REVIEW_MODEL:?set a served model ID}" \
BENCH_REPEATS=2 BENCH_CONCURRENCY=2 ./run.sh
```

历史批请求的模型标识为 `gpt-6.1-sol` 和 `deepseek-v4.1-flash-1214`。系统提示、唯一工具、逐轮上限和日志格式见 [messages_agent.py](harness/messages_agent.py)。实测配置见 [实验记录](research/EXPERIMENT.md)。每次试做只有新建的消息列表和独立公开目录。命令在 /app 中启动，单条 120 秒。模型最多 64 轮，每轮默认请求 max_tokens=16,384。可加 `BENCH_MAX_TOKENS=65536` 复跑两模型等额对照。可加 `BENCH_EVAL_TASK=notebook-rebase` 仅重测该题的模型，仍会执行两题的所有控制。代理回报的 output_tokens 可高于此请求值，账面用量直接按 API 统计，不推断其内部计数规则。Harbor 总时限 1,800 秒。网络只用于宿主调用模型。服务中断、缺结束事件和模型标识变化都按异常处理。接口不回传账单时费用保留 null。完整可观察记录在 `evaluated/<trial>/agent/observable.jsonl`，文件快照在命令之间按变化记录，不保存服务端私有推理或认证数据。托管服务可能复用前缀计算，独立会话不复用对话消息和文件。

## 信任边界和复核

- `harness/audit.py` 只使用可信参考解与判分库构造反例。两题的 `guard.py` 和 `cell.py` 各自随任务独立发布。受测代码只作为文本送往资源受限的子进程。Linux 原生 x86-64 和 arm64 的过滤表在子进程执行候选前安装。只保留数据管道与必要的运行时系统调用。未实测 arm64。
- 独立 verifier 只接收指定的 Python 包。候选文件不可以修改可信 helper 或测试。分数由父进程及 `test.sh` 给出。拒绝重复 JSON 键、不合规数值、未授权的编辑和不完整的策略。每次启动都会创建新的沙箱。隐私和计分仍依赖受信任的宿主、内核与 Harbor。
- `harness/image.py` 只处理锁定摘要的官方镜像层。`harness/requirements-linux-312.txt` 为实测版本，`harness/wheels.sha256` 校验离线包。离线包中的第三方 wheel 和官方镜像层沿用各自许可证。

## 交付

交付为可私下提交的 Git 仓库。包含 `.git` 和自导入起的全部提交，未包含导入前的历史。这与原始简报的完整历史要求有差距，详见 [来源](PROVENANCE.md)。解包后用 `git fsck --full`、`git log --oneline`、`git status --short` 检查。依赖包是可选的本地运行缓存，不进 Git。评审复跑前可使用 `git clone --no-local` 从解包目录建立干净副本。项目说明没有指定公共仓库或发布账号。请保持测试、参考解、运行记录对被测 Agent 不可见。

项目级 AI 指令和工具配置随源码保留。原包未包含 AGENTS.md 或 CLAUDE.md。不得把个人 MCP、服务地址、私有鉴权配置或模型账号文件放入仓库。

参考资料包括 [Harbor 任务格式](https://github.com/harbor-framework/terminal-bench-science/blob/main/CONTRIBUTING.md)、[独立 verifier](https://docs.harborframework.com/tasks/separate-verifier)、[VS Code 虚拟文档](https://code.visualstudio.com/api/language-extensions/embedded-languages) 和 [Stripe 批次对账](https://docs.stripe.com/reports/payout-reconciliation)。两题采用自建项目、合成数据及题面公开的模拟规则。

## V2 扩展验证

在已按路径 A 运行过默认验收的工作区执行以下命令。V2 证据索引复制了正式作答的可观察轨迹、提交包、控制和判决。原始日志中的本地路径脱敏为 /project 和 /runtime。V1 证据独立保留。

```bash
bash harness/extended.sh
bash harness/check_evidence.sh
./harness/recheck.sh notebook-rebase tasks/notebook-rebase/solution
./harness/recheck.sh settlement-desk tasks/settlement-desk/solution
# 已存候选用 trial 下的 artifacts/app 替换上面的 solution 路径。
trial=$(find runs/evidence/v2 -path '*/evaluated/*__?*/agent/observable.jsonl' -print -quit)
# 或指定一个试做目录，重放包发生变化后的全部快照
python3 -ISB harness/replay_turn.py "${trial%/agent/observable.jsonl}"
```

两组试做均设 BENCH_MAX_TOKENS=65536、BENCH_CONCURRENCY=4。探索批 BENCH_REPEATS=2，确认批为 5。服务凭据只在可信宿主侧使用。控制、模型、重放分开统计。扩展重放依赖路径 A 的固定 OCI 和 Linux 命名空间。

### 评审抽查

在 [逐次交付](runs/evidence/v2/SESSIONS.md) 选择一次试做可以直接查看改动后的包、可观察轨迹及判分。下列命令不会调用模型，使用路径 A 的 Linux 环境在仓库根目录运行。前六个小探针依赖宿主 Python 3.12 与 seccomp，在受限子进程执行已归档的代码。全量重放使用固定 OCI 环境。

```bash
python3 -ISB harness/probe_recovery.py
python3 -ISB harness/probe_remap.py
python3 -ISB harness/probe_options.py
python3 -ISB harness/probe_reserve.py
python3 -ISB harness/probe_rollback.py
python3 -ISB harness/probe_identity.py
python3 -ISB harness/probe_noop.py runs/evidence/v2/20*Z/evaluated/*__f253ytw
python3 -ISB harness/probe_noop.py runs/evidence/v2/20*Z/evaluated/*__nJ6RCfp
python3 -ISB harness/probe_noop.py runs/evidence/v2/20*Z/evaluated/*__Py8rG8Q
bash harness/holdout.sh
```

正式判决只来自 Harbor 交付。初始程序、过程快照、独立修复、额外泛化样例和控制实验均单列。模型 API 的计数以服务返回为准，可见轨迹不含服务内部推理。

归档共 28 次真实尝试。确认批 DeepSeek 的 summary.json 原样保留 failed 状态。TKwctXv 达到 1,800 秒，程序原始分 1，会话未正常结束。汇总使用其余 27 次有效会话，细节见 [分析](ANALYSIS.md)。默认离线验收校验控制结果。另运行 bash harness/check_evidence.sh 会核对历史试做及异常记录，不重发模型请求。


委托指定的 ds1017 复测使用请求名 deepseek-v4.1-flash，服务返回 deepseek-v4.1-flash-1017。适配器 1.4 对这一个已核实的版本映射作严格检查，并在 start 事件记录 served_model。GPT 同样使用 1.4。历史 1214 批的原始命名与证据保留。复测仍设置 BENCH_MAX_TOKENS=65536、BENCH_REPEATS=5、BENCH_CONCURRENCY=4。

正式报告同时提供 [Markdown](REPORT.md)、[PDF](report/REPORT.pdf) 和 [LaTeX](report/REPORT.tex)。[简报验收对应表](research/BRIEF-CHECKLIST.md)列出每项要求的证据位置。PDF 的生成依赖独立于任务离线运行。

ds1017 的最小复现还包括共享预算（2、3、5 分只能查两次）和失效诊断被丢弃后的部分提交。下列脚本只重放已归档快照及独立副本。

```bash
python3 -ISB harness/probe_budget.py
python3 -ISB harness/probe_partial.py
python3 -ISB harness/probe_partial_repair.py
```
