# fsspec 仓库级缺陷修复：来源与选择状态

本题使用内部流水线生成的真实 fsspec 仓库任务，固定上游锚点、生成快照与容器 digest。本次完成联合参考修复兼容、判分加固、离线环境适配及独立复测。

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

上游 commit 标识来源锚点，实际作答与复现以生成快照及镜像 digest 为准。99 个问题的生成来源沿用原流水线材料；本次没有把该锚点描述为已经独立证明的全历史最优共存版本。

## 计数与评分口径

99 个评分缺陷；434 个唯一 F2P 节点；原生基线 P2P 1,808 项、66 项忽略。逐缺陷 P2P 有 634 次节点出现，去重后 601 个。评分按修复缺陷比例并经过原生回归门禁，部分修复单列。每次同时汇报原生与逐缺陷回归，避免仅显示总分掩盖局部回归。

[当前 Oracle 回执](../../runs/evidence/software-current/oracle-evidence.tgz)绑定联合补丁与当前隐藏测试包；普通候选路径两次达到 99/99。完整控制门禁及模型试做以 runs 状态为准。

## 本次构建与验证范围

联合参考补丁通过普通候选路径，两次达到 99/99；白卷、标记伪造、reward 伪造和直接测试框架篡改均得 0。完整控制、源码哈希、四条有效模型试做及其候选补丁保存在 runs/evidence。任务构建和来源约束、参考联合补丁兼容性处理分别见 authoring/WORKFLOW.md 与 authoring/fsspec。

公开目录核对覆盖固定版本的 SWE-sweep、Terminal-Bench 和 Terminal-Bench-Science，结果见 [重叠核对](../provenance-audit/README.md)。同仓库的旧 Terminal-Bench 任务补充 open_async；当前基线已含该实现，当前任务采用不同快照与多模块缺陷契约。

[逐次结果](../../runs/evidence/model-runs/README.md) · [科学独立验证](../nicer-joint/ARCHIVE-VALIDATION.md)
