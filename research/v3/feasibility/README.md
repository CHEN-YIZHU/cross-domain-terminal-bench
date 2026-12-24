# V3 候选可行性检查（尚未冻结）

这些是已执行的构建探针，不是正式任务或模型试做。脚本内 `/tmp/takehome-v3-*` 路径仅属于独立的 authoring 容器，不应在模型作答容器中保留。RLE 会话使用委托指定的 business_id / tool_type，源码与数据已导出并校验；该会话现已确认销毁。

## 软件候选

真实仓库 fsspec/filesystem_spec；历史目标 bf64bdf40ca7047f86ae146ac36e5765bf581bf1。缓存刷新元数据、独占创建、批量文本读取及异常清理来源于上游 PR 2476、2482、2547。Gold 仅组合其生产代码补丁；独立 API 探针没有复制上游测试补丁。2547 明确披露来自源码检查并使用 Codex，不能称为生产事故。

`test_cached.py`、`test_core.py`、`test_api.py` 三文件的 admitted native subset：历史目标和 Gold 各 295 passed / 37 skipped / 1 xfailed。不是全量上游测试。独立探针 Gold 29/29，历史目标 4/29；目标的四项通过均是 binary 正常控制，因此不能将 4/29 当成能力分或给白卷加分。正式 0/1 判分和分项门槛仍需完成。

去重范围：固定 R2E-Gym-Subset revision 2e8108ff942f24fcb5686badfaf7f9a8808566d5 的全部 4,578 行、R2E-Gym-V1 revision 903d405799ac435061c41e72260c81ca5100f964 的全部 8,101 行，仅投影 repo/commit 元数据，均未命中。先前 dataset-server 的零结果存在 partial=true 且仓库字段格式有误，已作废，不能用作完整去重证据。完整投影回执在 runs/evidence/v3/preflight/。

Terminal-Bench d28711d0da2675d0bb1d56de45ae5df6082438a3 有 swe-bench-fsspec，其要求是 DirFileSystem.open_async 转发，与本候选缓存状态/文本语义不同。仓库相同不能自动证明任务重复或原创；正式准入仍须保留问题机制比较和检查范围。没有使用该公开题的题面、解答或测试。

## 科学候选

NASA HEASARC 官方 AWS 镜像的 NICER Crab 观测 1013010101（2017_08），原始 EVENTS 16,479,047 行。当前派生样本选择已有 DET_ID=0 与原生 common GTI，289,215 行、575 GTI、GTI 总时长 1503.3229770064354 秒；没有合成光子或人为增加空档。选择脚本、原始/派生 SHA-256 和日志一并保留。尚须核清 GTI 边界、重分发说明及最终科学契约；当前派生文件不是已冻结正式数据。

PINT 1.1.1 对 24 个采样时刻的重心时间，与独立 Astropy + DE421 + cubic orbit + Einstein 项近似比较，最大差约 10.6 微秒。独立近似尚未包含太阳 Shapiro delay，不能宣称最终精度或完整独立科学验证。未实施的完整周期搜索、相位曝光校验、容差校准、错误科学管线对照均不计为已完成。

## 隔离探针与后续门槛

实际 RLE root 父进程启动 uid=65534 子进程，子进程能读公共文件并写 scratch，不能读 root 私有目录，也不能恢复 root。此探针不等于最终 verifier 隔离审计通过：完整 artifact transfer、权限、进程、伪造 reward 与测试身份校验尚须实现。

所有真实输出在 runs/evidence/v3/preflight/。目前没有 V3 GPT 或 ds1017 试做、token 或费用数据；不能引用 V2 成绩代替。任务定义、独立 verifier、离线构建、Oracle/NOP/错误解与漏洞审计、版本冻结、真实同预算试做和干净克隆复跑仍待完成。
