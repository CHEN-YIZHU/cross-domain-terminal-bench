# fsspec 仓库级缺陷修复：来源与选择状态

已按本次选题决定，将该历史缺陷合成包选为软件工程交付方向。当前已替换默认 tasks 和运行入口，正在独立工作目录验收。旧题归档和历史成绩已按要求清理，Git 修改保留在工作区。正文使用技术名称，文件来源与内容哈希继续留档。

## 固定版本

| 对象 | 已核对值 | 含义 |
|---|---|---|
| 上游仓库 | fsspec/filesystem_spec | 真实项目 |
| 题包声明的上游 commit | `49e6189b2cd8ee95b9357bff6a5671ea3b32c2ca` | task.toml、swesweep_eval.json 与原始清单一致 |
| 上游提交标题 | `changelog (#2005)` | [固定上游提交](https://github.com/fsspec/filesystem_spec/commit/49e6189b2cd8ee95b9357bff6a5671ea3b32c2ca)，变更为 docs/source/changelog.rst |
| 实际作答 baseline | `c0930bfe0f89996f05dc551017bd45b6a5448289` | 模型终端 git log 与控制实验共同核对；标题 filesystem_spec maxbug source |
| 作答 baseline 日期 | 2026-11-23 00:27:25 UTC | 生成快照的 Git 日期，不是上游 commit 日期 |
| 原清单 SHA256 | `fd19990605fdc71a805feb546508d7008dc8b98601ac57b794b0f3babeaa711f` | 来源内容绑定 |
| 私有原题包 SHA256 | `ed5409cb470511ebb5379800363ab0e1b81a54b7b5e2d085b982811aeb9a4717` | 原始输入归档，不含模型答案 |
| Agent 镜像 digest | `sha256:f3fec5d4881625d12d0a6f1f9d358d1c6141a8d23219b4b0b3a43e6463beb9f2` | 作答端 |
| verifier 镜像 digest | `sha256:08b7de1a0f27349f4516abb5991da0196fb2fa5dc7b6db207da55bed37a6d130` | 独立判分端 |

上游 commit 是来源锚点，实际任务是生成后的快照。当前不能证明两棵源码树等同，不能声称 99 个问题全部原样共存于该上游 commit，也不能根据最终 manifest 反推该版本是全历史的最佳共存点。后续须恢复候选缺陷来源和生成记录，形成逐项映射。

## 计数与评分口径

99 个评分缺陷；434 个唯一 F2P 节点；原生基线 P2P 1,808 项、66 项忽略。逐缺陷 P2P 有 634 次节点出现，去重后 601 个。评分按修复缺陷比例并经过原生回归门禁，部分修复单列。每次同时汇报原生与逐缺陷回归，避免仅显示总分掩盖局部回归。

[当前 Oracle 回执](../../runs/evidence/software-current/oracle-evidence.tgz)绑定联合补丁与当前隐藏测试包；普通候选路径两次达到 99/99。完整控制门禁及模型试做以 runs 状态为准。

## 本次工作与待验收项

本次已完成自有目录复制、内容绑定、独立 CPU 离线控制、独立 verifier、真实 MiniEnvironment 终端预检及同预算模型试做启动。本次复用已有流水线题包，不能描述为本次从零独立生成全部 99 项。

交付验收仍需补齐：公开基准原题重叠排查、逐缺陷仓库契约对应关系、联合参考修复兼容性、判分收集完整性及候选代码攻击面审计、可公开复跑的镜像或离线构建入口，以及新交付提交的干净克隆 ./run.sh 验收。更名本身不构成原创性证明。完整源材料和公开重叠范围未核验前，报告不能宣称满足“不得照搬或改写公开基准已有任务”的要求。

所有修改暂留本地；不修改共享源代码，不提交或公开原题包。最新逐次结果见[状态快照](../../runs/evidence/evaluation-status/latest-verified.json)。
