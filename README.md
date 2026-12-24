# 跨领域 Terminal-Bench

[构建报告](REPORT.md) · [造题源码](authoring/README.md) · [交互评审页](report/site/index.html)

| 正式任务 | 领域 | 交付物 |
|---|---|---|
| `fsspec-io-contracts` | 软件工程 | 修复真实 fsspec 历史版本的文件发布链路 |
| `nicer-crab-timing` | 科学计算 | 从真实 NICER 观测计算质心时间、周期、折叠计数与相位曝光 |

每题在 `tasks/` 中提供 Harbor 配置、题面、环境、参考解和隐藏测试。两题均使用独立 verifier。默认入口使用 CPU-only Docker，不需要内部 RLE 权限或模型账号。

## 独立环境复跑

需要 Linux/amd64、Python 3.12、Docker Engine 和 Docker Compose v2。以下是可联网的准备步骤。镜像按发布的 digest 拉取，离线 wheel 归档在交付物中单独提供。

```sh
python3 -m pip install -r requirements.txt
docker pull --platform linux/amd64 docker.io/library/python:3.12.12-bookworm@sha256:c0abd0758831ad99b7a29e0c1a875da9c4abb9a2e3f21e2eeb585dbcadfb6cd0
tar -xzf /path/to/terminal-bench-offline-inputs-linux-amd64.tgz -C .
```

完全隔离的宿主可以在一台联网机器先准备上述镜像与宿主 Python 依赖，再通过 `docker save` 和 `docker load` 导入同一镜像。任务 wheel 存在 `vendor/`，运行时校验所有已锁定的散列。

```sh
./run.sh
```

入口构建两题，依序对每题运行两次参考解、一次白卷和一次错误解，保存逐次判分、检查和合并汇总到 `runs/paired-*/`。默认用 Docker 本地镜像缓存构建，构建步骤和容器运行使用无网络配置。可指定 `./run.sh --task nicer-crab-timing` 或 `./run.sh --task fsspec-io-contracts`。初始离线材料缺失时入口会报出所需镜像或文件。

冻结运行时的完整实测记录存于 [runs/evidence/release-validation](runs/evidence/release-validation/)，包括逐次判分、日志、隔离探针及 Git 提交号。正常门禁顺序为 1、1、0、0。

## 接入评审 Agent

先运行一次 `./run.sh` 以核验依赖并准备构建上下文。从仓库根目录使用同一离线后端，换成评审 Agent 注册名和模型名。Agent 的模型请求需要由宿主执行。

```sh
export PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}"
harbor run -p tasks/fsspec-io-contracts -e harness.reviewer_docker:OfflineDocker -a YOUR_AGENT -m YOUR_MODEL -k 2 -n 1 -r 0
harbor run -p tasks/nicer-crab-timing -e harness.reviewer_docker:OfflineDocker -a YOUR_AGENT -m YOUR_MODEL -k 2 -n 1 -r 0
```

模型鉴权留在宿主。评价正式整题分 0/1，软件题另报 F2P 和 P2P，科学题另报 18 项数值检查。网络或启动异常应与正常作答失败分开。

## 已存历史与内部复跑

另可在已获授权的环境使用 `./run.sh --backend rle`。宿主按需设置 `V3_COMPANY_HARBOR`、`V3_RLE_CREDENTIALS`、`V3_WHEELS` 及 `FSSPEC_IO_WHEELS`。这些设置与任何凭据均在仓库之外。

单观测 NICER 是此交付快照的正式科学题。多观测候选及旧任务在 Git 祖先 `b557aef` 中保留，候选五项离线对照和模型阶段证据仍可查阅。[多观测证据](research/nicer-joint/README.md) · [宇轩历史 Paperpipe 对照](research/v3/references/swe-sweep/FSSPEC-COMPARISON.md)
