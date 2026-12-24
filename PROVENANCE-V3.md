# V3 来源与 Git 历史边界

委托于本轮要求基于 V3 开始新的 Git 仓库。本仓库从原开发仓库 commit bb533cacd3b6a5c8c4d1574da1b5952634477a0e 的 tracked-files 快照初始化，不改写或删除原仓库历史。

原私有仓库：https://github.com/CHEN-YIZHU/cross-domain-harbor 。原 V1 tag v1-baseline 为 229b3a7fb04080494c174d91166d78d29f572975；V2 tag v2-baseline 为 d4d34d97c953b4b84c92a9223a9abc41ac32cd2a。V3 接管阶段提交 c07b9fa 至 bb533ca 保留在原仓库的开发分支和历史 bundle 中。

新仓库第一次提交 e7f812ba3f276166dcdd651f1f3007796ad7e98f 是准确快照导入；后续改动在新历史逐步提交，不 squash。旧历史不作为本仓库的父提交。此安排源于委托的新仓库要求；原始简报的全程历史通过原仓库与 bundle 追溯，不能声称新仓库单独包含全部原始开发提交。导入旧项目前已按委托排除的 30 次提交没有恢复，原历史缺口仍存在。

快照 tar SHA-256：35ef87af476a483a49bdef6b51619a45ab9a66d2388c78bf12b8b02e67d9226e。
原仓库全引用 bundle SHA-256：5550ca50cb527513bdb8d9d69af2d6b3e1bf9ae39acc5ebd91c8bdeecb0bd26e。

原 bundle 位于独立工作区父目录 pre-v3-history-bb533ca.bundle，不作为二进制缓存重复提交至 Git；最终交付将一并保留。参考 pipeline 的逐文件来源在 tools/reference_pipeline/upstream-samelang-r2/SOURCE_MANIFEST.json。

旧 tasks、runs、REPORT-V2.md、ANALYSIS.md 和相关研究文件均为 V2 或已标注的历史证据，不计入 V3 模型实验。V3 正式语义及评分版本须先冻结再试做。
