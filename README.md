# 跨领域 Terminal-Bench

[构建报告](REPORT.md) · [任务合成流程](authoring/WORKFLOW.md) · [当前证据](runs/evidence/README.md)

| 任务目录 | 领域 | 工作与判分 |
|---|---|---|
| `tasks/fsspec-repository-repair` | 软件工程 | 从真实仓库发现并修复缺陷；99 个评分单元，434 个 F2P，原生回归门禁 |
| `tasks/nicer-archive-timing` | 科学计算，作者非专长领域 | 11 份真实 NICER 产品审查与四观测计时；75 项成果检查，整题 0/1 |

每题提供题面、环境、参考解和隐藏测试。Agent 与 verifier 使用独立容器。任务执行仅使用 CPU；模型请求及认证由宿主处理。

## 已核验结果

### fsspec 仓库级缺陷修复

| 模型 | 次序 | 得分 | 修复缺陷 | F2P | 原生 P2P | 逐缺陷 P2P | 作答耗时 |
|---|---:|---:|---:|---:|---:|---:|---:|
| GPT-6.2 Sol | [1](runs/evidence/model-runs/fsspec-repository-repair/gpt-6.2-sol/run-1/README.md) | 0.0303 | 3/99 | 4/434 | 1808/1808 | 601/601 | 12.80 分钟 |
| GPT-6.2 Sol | [2](runs/evidence/model-runs/fsspec-repository-repair/gpt-6.2-sol/run-2/README.md) | 0.0909 | 9/99 | 35/434 | 1808/1808 | 601/601 | 8.93 分钟 |
| deepseek-v4.1-flash-1017 | [1](runs/evidence/model-runs/fsspec-repository-repair/deepseek-v4.1-flash-1017/run-1/README.md) | 0 | 0/99 | 0/434 | 1808/1808 | 601/601 | 93.08 分钟 |
| deepseek-v4.1-flash-1017 | [2](runs/evidence/model-runs/fsspec-repository-repair/deepseek-v4.1-flash-1017/run-2/README.md) | 0 | 0/99 | 0/434 | 1808/1808 | 601/601 | 95.98 分钟 |

作答耗时按各次 Agent 执行阶段的最终记录统计。

### NICER 目录审查与多观测计时

| 模型 | 次序 | 得分 | 成果检查 | 分项结果 | 作答耗时 |
|---|---:|---:|---:|---|---:|
| GPT-6.2 Sol | [1](runs/evidence/model-runs/nicer-archive-timing/gpt-6.2-sol/run-1/README.md) | 1 | 75/75 | 各分项满分 | 7.92 分钟 |
| GPT-6.2 Sol | [2](runs/evidence/model-runs/nicer-archive-timing/gpt-6.2-sol/run-2/README.md) | 1 | 75/75 | 各分项满分 | 5.84 分钟 |
| deepseek-v4.1-flash-1017 | [1](runs/evidence/model-runs/nicer-archive-timing/deepseek-v4.1-flash-1017/run-1/README.md) | 1 | 75/75 | 各分项满分 | 105.72 分钟 |
| deepseek-v4.1-flash-1017 | [2](runs/evidence/model-runs/nicer-archive-timing/deepseek-v4.1-flash-1017/run-2/README.md) | 0 | 67/75 | 筛选、时钟、计数、曝光各 10/12，其余满分 | 127.06 分钟 |

每题、每个模型的两次试做分别存入 [model-runs](runs/evidence/model-runs/README.md)，可直接查看轨迹、代码和判分。八次有效试做均已完成。默认入口的控制验收见 [完整运行](runs/evidence/final-acceptance/README.md)：10 组、12 次执行，两题 Oracle 各两次为 1、白卷均为 0。

## 文件结构

```text
tasks/
  fsspec-repository-repair/   软件工程题
  nicer-archive-timing/       科学计算题
    instruction.md           Agent 可见题面
    environment/             公开数据、依赖与容器环境
    solution/                参考解
    tests/                   独立 verifier 使用的隐藏测试
harness/
  run.sh                     构建、验证、评审 Agent 试做及汇总
  cli.py                     统一命令入口
  reviewer.py                API 接入与评审 Agent 调用
  agent-config/              Agent 配置、模型预算和实际运行器源码
    reviewer.env.example     API URL、API key 及运行参数模板
authoring/                   任务构建、数据准备及科学核验代码
runs/evidence/
  model-runs/                每题、每个模型的两次完整记录
  final-acceptance/          最终全新 clone 的 ./run.sh 展开记录
  complete-run/              前轮完整控制的展开记录
  current-controls/          完整漏洞审计及日志
  full-yaml/                 软件题逐次试做记录
  nicer-archive-models/       科学题逐次模型轨迹与判分
figures/                     两题的构建流程图
REPORT.md                    主报告，正文约 3000 字以内
README.md                    环境准备、目录和评审接入说明
run.sh                       根目录入口，转发到 harness/run.sh
```

两道题都遵循题面、环境、参考解和隐藏测试的目录结构。`tasks/` 提供可执行题包，`authoring/` 保留构建方法，`runs/` 提供结果证据。Agent 工作区只加载公开输入，隐藏测试由另一 RLE session 或容器执行。

## 准备运行环境

宿主需要 Linux/amd64 和 Python 3.12。先在宿主联网准备依赖，再离线运行任务容器。

```sh
python3.12 -m venv .venv
. .venv/bin/activate
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m harness.dependencies --online
```

科学依赖由 `harness/science-wheels.json` 固定文件名和 SHA-256。也可导入已准备好的离线依赖，设置 `BENCH_WHEELS` 指向含 `science/` 的目录。当前宿主和依赖准备状态在验收记录中单列。

最终交付另附 `offline-dependencies-linux-amd64.tar.gz`，含本轮新 venv 实际使用的宿主 wheel 和固定科学 wheel。将其解压到仓库外，例如 `/opt/tb-deps`：

```sh
.venv/bin/python -m pip install --no-index --find-links /opt/tb-deps/host-wheels -r requirements.txt
export BENCH_WHEELS=/opt/tb-deps/wheels
```

包内 `FILES-SHA256.json` 可逐文件核验。离线依赖包与 Git bundle、含 `.git` 的项目压缩包一起交付；固定容器镜像和公司 RLE 接入库按下述授权方式准备。

RLE 路径使用已授权的公司 Harbor 环境，宿主设置 `BENCH_COMPANY_HARBOR` 和 `BENCH_RLE_CREDENTIALS`，分别指向适配库和私有认证文件。认证文件留在仓库之外。资源请求为 1 CPU、4096 MiB，上限为 4 CPU、16384 MiB。

Docker 路径需要 Docker Engine 与 Compose v2，并提前准备以下固定镜像。软件镜像需要相应仓库的授权拉取权限，也可通过 `docker save/load` 离线导入。

```sh
docker pull docker.io/library/python:3.12.12-bookworm@sha256:c0abd0758831ad99b7a29e0c1a875da9c4abb9a2e3f21e2eeb585dbcadfb6cd0
docker pull ccr-29e67cht-pub.cnc.bj.baidubce.com/swe-agent-dev/swe-sweep-paper-base@sha256:f3fec5d4881625d12d0a6f1f9d358d1c6141a8d23219b4b0b3a43e6463beb9f2
docker pull ccr-29e67cht-pub.cnc.bj.baidubce.com/swe-agent-dev/swe-sweep-paper-base@sha256:08b7de1a0f27349f4516abb5991da0196fb2fa5dc7b6db207da55bed37a6d130
```

## 无人值守构建与验证

```sh
./run.sh
```

已设置 RLE 认证路径时默认使用 RLE，其余情况默认 Docker。未配置模型时执行控制验证；配置 BENCH_MODEL 或 --model 后，在控制通过后继续真实 Agent 试做与汇总。可用 `BENCH_BACKEND` 或 `--backend` 明确选择。入口核对依赖、运行 Harbor lint、创建独立任务与判分环境，对每题运行两次 Oracle、白卷与错误解，并生成 `runs/current-*/summary.json`。软件题另外检查真实终端回归基线、标记伪造、reward 伪造、测试框架篡改和不完整修复。

```sh
./run.sh --backend rle --full-audit
./run.sh --backend docker --task nicer-archive-timing
```

`--full-audit` 增加科学题的错配轨道、重复计数、窗口、时间零点及等价解对照。所有控制使用已有代码和数据，模型 API 请求数为 0。已配置模型时，`--controls-only` 可单独执行控制验证。运行异常会使验收退出码为非零并保留日志。

## API 配置与评测入口

统一入口为 `./run.sh`，执行实现位于 `harness/run.sh`。配置评审服务的 URL、模型名和 API key 后，同一入口会先完成构建与控制验证，再创建独立作答环境运行评审 Agent。已通过且哈希一致的本地控制记录可复用。API key 支持终端隐藏输入和 `BENCH_API_KEY` 环境变量；模型请求在宿主执行。`--controls-only` 可显式只运行构建和验证。

```sh
export BENCH_BASE_URL="https://api.example.com/v1"
export BENCH_MODEL="openai/your-model"
export BENCH_API_FORMAT=openai
./run.sh
```

默认采用 Harbor 的 `terminus-2`，每题独立试做两次。可用 `--agent` 接入自己的 Harbor Agent，用 `--task` 选择单题、`--repeats` 设置次数。OpenAI 兼容服务使用带 provider 前缀的模型名；Messages 兼容服务使用 `--api-format anthropic`。

无人值守运行可复制 `harness/agent-config/reviewer.env.example` 为 `.env.local`，在本机填写配置后执行：

```sh
cp harness/agent-config/reviewer.env.example .env.local
# 在本机填写 .env.local 中的连接配置
set -a
. ./.env.local
set +a
./run.sh
```

复用本项目 Mini-SWE-Agent，软件题完整加载 `harness/agent-config/fsspec-mini-swe.yaml`，包括 system、instance、observation、format-error 以及环境字段。采用 Messages API：

```sh
export BENCH_API_FORMAT=anthropic
export BENCH_AGENT=matched-mini
export BENCH_MODEL=deepseek-v4.1-flash
./run.sh
```

该配置固定实际试做的两个模型标识，DeepSeek 服务返回值需为 `deepseek-v4.1-flash-1017`；GPT 使用 `gpt-6.2-sol`。其他模型可通过评审自己的 Harbor Agent 接入。用量、轨迹、分项成绩与异常写入 `runs/review-*/`；API key 留在宿主环境，命令参数和汇总文件使用模型标识及运行配置。

GPT 的当前请求重试策略为最多 2 次额外尝试，间隔 2 秒、8 秒；仅重试临时传输故障。SDK 重试仍为 0，DeepSeek 请求层重试为 0。请求重试包含在原作答时间预算内，逐次原始响应和签名写入 `transport-events.jsonl`；每条记录注明实际策略，已归档成绩沿用原冻结配置。

## 接入评审 Agent

评审可换用自己的 Harbor Agent，按相同输入和隔离后端运行。模型认证保留在宿主。

```sh
export PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}"
export BENCH_WHEELS="${BENCH_WHEELS:-$PWD/vendor/science-wheels}"
export NICER_OFFLINE_RECEIPTS="$PWD/runs/network-receipts"
harbor run -p tasks/fsspec-repository-repair -e harness.software_environment:SoftwareRLE -a YOUR_AGENT -m YOUR_MODEL -k 2 -n 1 -r 0
harbor run -p tasks/nicer-archive-timing -e harness.science_environment:ScienceRLE -a YOUR_AGENT -m YOUR_MODEL -k 2 -n 1 -r 0
```

Docker 环境将 `-e` 改为 `harness.reviewer_docker:OfflineDocker`。复用本项目 Mini-SWE 适配器时，安装 `requirements-agent.txt`，分别使用 `harness.agents:SoftwareMiniSWE` 与 `harness.agents:ScienceMiniSWE`。预算与实际使用过的适配代码见 [Agent 配置](harness/agent-config/README.md)。

软件题按完整修复缺陷比例计分，新增原生回归触发零分；科学题全部成果检查通过时得 1。API 和环境异常单列。当前两题的完整验收、逐次模型成绩及原始日志索引见 [runs/evidence](runs/evidence/README.md)。
