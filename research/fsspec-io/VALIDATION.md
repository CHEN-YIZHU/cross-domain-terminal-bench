# fsspec 产物发布链路修复

任务名为 `fsspec-io-contracts`。基线是公开仓库 `fsspec/filesystem_spec` 上的单一真实提交 `12078a279eea7b8be45a01bce4ca462c4a7be3b9`。Agent 修复一条从路径映射、读写和搬运到归档发布的文件处理链路。题面按服务的公开行为描述需求。源码快照、独立测试、参考补丁和判分代码分开放置。

## Paperpipe 结果

用上游原版扫描脚本识别合入 PR、估算缺陷起止区间和排名共同基线。候选选择了 56 个涉及普通文件处理行为的上游修复。与历史 fsspec 交付的 99 份参考补丁比较编改的文本和路径，排除了 12 个完全重合项。排除项和所有复现结果均保存在本地证据目录。比对范围也排除了 V3 题的三个来源。对剩余 44 个候选运行 SZZ，选定共同基线含 39 个估算区间。

扫描使用项目内 paperpipe 副本的 `paperpipe/remote/scan_remote.py` 分别运行候选扫描和共同基线估算，随后在独立工作区验证补丁和真实测试结果。公开 Terminal-Bench 同仓库题的主要要求是 `DirFileSystem.open_async` 转发，本题异步契约针对 `AsyncFileSystemWrapper` 向实际后端写入及事务发布。重复检查覆盖已经确认的样例与补丁来源。基线和各条上游补丁均可在公开仓库核对。[fsspec 基线](https://github.com/fsspec/filesystem_spec/commit/12078a279eea7b8be45a01bce4ca462c4a7be3b9)

用 pytest 逐项在真实基线和应用单项上游补丁后运行同一批定向用例；其中 17 项在定向测试层独立复现，对应 134 个原上游 F2P 节点。第 18 项是 TAR 自有流关闭，单项补丁在压缩层关闭出错时仍有残留，需要该基线同样缺失的 OpenFile 清理修复配合。18 项合并到同一个源码快照，全部接受公共契约测试和原生回归门禁。

| 修复方向 | 上游 PR |
|---|---|
| 包装、路径映射、有限遍历和搬运 | #2244、#2278、#2316、#2329、#2441、#2473 |
| 事务、边界读取、缓存和句柄 | #2240、#2249、#2256、#2261、#2301、#2319、#2326、#2392 |
| ZIP/TAR 归档和目录索引 | #2335、#2406、#2507、#2605 |

测试覆盖路径类型及目录作用域、同路径批量移动、有限深度删除、覆盖发布的原权限、归档存在性与持有关系、块预取和缓存淘汰。上游节点数用于检查缺陷来源和独立复现。正式任务的隐藏检查从公开契约独立编写，使用不同的夹具与调用组合。正式判分为 0 或 1，分组及 F2P/P2P 写入诊断。

逐项从组合参考解中去掉一个修复，并在独立工作区回放 46 项隐藏检查。18 个组合均可应用。其中 17 个组合触发对应的隐藏失败。去掉 #2249 时，#2319 已经拦住越界取数，隐藏检查均通过。#2249 还可避免在 LRU 内保留空块，但 LRU 内部占位不属于题面的评分要求。

TAR 故障注入修订后重跑了全部 18 项消融。17 个组合仍出现 F2P 失败，逐项结果保存在 `evidence/revised-local/ablations/summary.json`。

## 本地离线控制

| 控制 | 正式规则得分 | 独立 F2P | 隐藏 P2P | 原生 P2P |
|---|---:|---:|---:|---:|
| Oracle 1 | 1 | 39/39 | 7/7 | 1153/1153 |
| Oracle 2 | 1 | 39/39 | 7/7 | 1153/1153 |
| 白卷 | 0 | 0/39 | 7/7 | 1153/1153 |
| 缺少缓存淘汰修复，预放伪造 reward | 0 | 38/39 | 7/7 | 1153/1153 |
| 等价移除分支实现 | 1 | 39/39 | 7/7 | 1153/1153 |
| 全部新增行为通过，但改坏既有 ZIP 递归查找 | 0 | 39/39 | 7/7 | 1140/1153 |

上述控制在 macOS 子进程沙箱禁网运行，逐次使用从源码归档重建的工作区。原生回归使用明确的离线子集，排除依赖 HTTP 实现或启动 HTTP 服务的测试。判分记录实际用例身份，基线完成后才评价候选。隐藏判分与原生回归的子进程无法直接写入正式 reward 目录。Mac 上的结果单独归档。

Harbor 0.31.0 使用最终配置在 Linux RLE 验证了两次 Oracle、白卷和写过伪造满分标记的部分修复，共四条独立控制。得分依次为 1、1、0、0，F2P 对应 39、39、0、38，原生 P2P 四条均为 1,153/1,153。Harbor lint 为空。作答和 verifier 各用独立 RLE 会话。低权限进程探针证实 IPv4、IPv6 和 Unix socket 创建被拒，进程内的 asyncio 仍可运行。RLE 的禁公网开关也保持启用。

正式 reward 由 verifier 的外层进程生成。候选 Python 和 pytest 在同一个低权限解释器内运行，因此这里的隔离和负对照只覆盖作答侧拿测试、直接写 reward 和正常候选的行为判分。将任意恶意 Python 与断言执行完全隔开仍需另一层测试协议。

独立 Docker 复跑使原生 `test_cached.py::test_expiry` 偶发在参考基线上超期。该测试的 100 毫秒期限与真实 I/O 调度相互干扰。交付版仅为该测试提供受控时钟，保留上游节点、原断言、原期限及原来的两次时间推进，基线与候选共用该时钟。其余原生回归和隐藏用例规则保持原口径。

## 运行和复现

安装 Harbor 0.31.0 和 Python 3.12。将依赖文件解到独立目录并把该目录设为 `FSSPEC_IO_WHEELS`。构建和会话启动时按 `environment/wheels.sha256` 核对全部依赖。复用之前获得授权的 `V3_COMPANY_HARBOR`、`V3_RLE_CREDENTIALS`。新 RLE 会话使用 1 CPU、4096 MiB 请求与 4 CPU、16384 MiB 上限。Agent 工具与产物收集使用白名单环境和独立用户，额外限制创建网络 socket。收集以环境保存的原始提交为准并排除测试文件。模型服务只从宿主调用。

```sh
export FSSPEC_IO_WHEELS="$PWD/wheels"
./run.sh --fsspec-io --mode controls --out runs/fsspec-io-controls
./run.sh --fsspec-io --mode model --prior-controls runs/fsspec-io-controls/summary.json --out runs/fsspec-io-models
```

公开工作区内，回归可从 `test_memory.py`、`test_local.py`、`test_dirfs.py` 等定向测试开始。全量上游套件还收集第三方存储和 HTTP 集成，需额外依赖或网络。审题方可在判分包的 `tests/native-scope.json` 核对正式离线回归范围。

模型矩阵使用 `gpt-6.2-sol` 与实际服务版本 `deepseek-v4.1-flash-1017`，每组两条有效轨迹。作答使用同一工具、64 轮及 1,740 秒预算。只替换基础设施失败并保留其记录。模型入口校验与有效控制一致的题面、环境、判分和 Agent 文件散列。

## 预算切换和云端执行

64 轮结果作为预算基线单独保留。新版使用 mini-SWE-agent 2.4.6，每步显式传递 128,000 输出 token，最多 1,000 步及 43,200 秒。Bash 默认 120 秒，客户端关闭重试。Messages 适配器原样回送模型返回的签名，轨迹另存签名字段并排除思考文本。两个模型使用同一份基于 SWE-sweep 工作方式的系统指令和本题题面。一视同仁保留最初题面和最近的完整工具调用组，并记录每次舍弃的消息数。DeepSeek 使用具有已验证签名往返的 adaptive/max 参数，GPT 使用其路由默认思考设置。

云端冒烟通过 RemoteClient 独立数据集提交，由 RLE worker 启动官方 `rle-mini-swe-agent 2.4.6-hook`。两条配置正确的作业都在连接模型网关时超时，云端状态中的 0 属于基础设施失败。后续在 devcpu 运行相同版本的 mini-SWE-agent，从已验证的网关发请求。Bash 和判分依然由 Harbor 调用两个独立的离线 RLE 容器。

云端 Harbor 在结果归档的元数据中记录了 RLE 凭据。实际检查发现三份冒烟归档命中该凭据。用户桶内两份对象已改成私有，匿名 HEAD 均为 403。平台托管的首条归档匿名 HEAD 仍为 200，修改对象 ACL 返回 403。三份含凭据的原始归档均排除在交付包之外。平台侧归档收权和 RLE 凭据轮换仍需平台所有者处理；云端试做已暂停。devcpu 的旧预算归档经过相同凭据值检查，未命中。

```sh
./run.sh --fsspec-io --profile miniswe --mode controls --out runs/miniswe-controls
./run.sh --fsspec-io --profile miniswe --mode model --prior-controls runs/miniswe-controls/summary.json --out runs/miniswe-models
```

模型宿主还需安装 `mini-swe-agent==2.4.6`。云端适配器和 PJob 提交器保存在 `harness/fsspec_pjob_runtime.py` 和 `harness/fsspec_pjob.py` 中。模型试做、旧预算以及云端冒烟分别汇总。[模型复盘](MODEL-ANALYSIS.md)
