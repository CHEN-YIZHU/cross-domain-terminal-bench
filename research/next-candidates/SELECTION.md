# 下一版选题比较与基线审计

本轮只做调研和控制复核，未实现替换任务。委托后续将优先方向收窄到 D4 科学计算，同时要求 D1 基于真实 issue。

当前两题固定在 v2-baseline，指向 d4d34d97c953b4b84c92a9223a9abc41ac32cd2a。研究分支 research-f1-replacement 与基线的 tasks、harness 和 run.sh 无差异。旧模型记录、已交付 bundle 和压缩包不修改。

## Terminal-Bench、DeepSWE 与镜像 catalog

Terminal-Bench 定义终端工作目标、环境和按产物验证的任务，允许科学计算、运维和软件工程等工作流。DeepSWE 是软件工程 Agent，其训练使用 R2E-Gym 环境，官方发布的评测使用 SWE-bench Verified。不能把模型名、任务集和环境 catalog 当成同一个对象。

- [Terminal-Bench 官方介绍](https://www.tbench.ai/news/announcement)
- [DeepSWE 官方说明](https://github.com/agentica-project/rllm/blob/main/examples/swe/README.md)
- [R2E-Gym](https://github.com/R2E-Gym/R2E-Gym)
- [SWE-bench 构造](https://www.swebench.com/original)

委托提供的内部 catalog 记录候选仓库、固定 commit、issue、测试线索及镜像引用，可以支持环境复用和真实源码检索。其条数、体积和迁移回执为委托提供，本轮未重新扫描或核验这个大库。任务要求是 Terminal-Bench 风格，并禁止直接改写公开基准任务。catalog 无需预存 Terminal-Bench 题。若候选本身已成为公开基准的实例，应排除直接搬运。固定镜像 digest 和原测试通过只证明环境可用，不自动证明任务原创、困难或判分可靠。本轮不操作 remote-agent 生产任务。

## Terminal-Bench-Science 可借鉴的部分

确切项目为 Terminal-Bench-Science，公开 v0.1.0 发布含 70 个任务，领域涵盖生命、物理、地球、数学和工程科学。它强调从科研实践出发、领域专家审阅、产物验证及数值阈值的解释。

- [官方发布说明](https://www.terminal-bench-science.ai/announcement)
- [作者指南](https://github.com/harbor-framework/terminal-bench-science/blob/main/CONTRIBUTING.md)
- [提案审阅标准](https://github.com/harbor-framework/terminal-bench-science/blob/main/rubrics/task-proposal.md)
- [现有任务](https://github.com/harbor-framework/terminal-bench-science/tree/main/tasks)

本轮读取的 GitHub main 文件树为 fc419feb6495613b40b4b8c7049ab93ca58087e0，目录下有 133 个 tasks/**/instruction.md。这个 main 数量包含发布后新增内容，不能替代 v0.1.0 的发布数量。检查仅是初步的主题与公开任务卡排重，没有证明全库无实质重合。未复制题面、参考解或隐藏测试。其公开提案标准里的目标成功率不作为本项目必须达到的低分指标。

## 候选比较

以下难度、开发成本与推荐顺序是根据数据和文档的工程判断，尚无候选的 Oracle、完整离线构建或模型试做。

| 候选 | 真实来源与任务目标 | 真正的难点 | 拟议判分 | 主要风险 |
|---|---|---|---|---|
| NICER 多观测时间系统与响应一致性 | NASA 公开 FITS、轨道与校准产品，交付有效曝光、光谱及独立的重心时间产物 | 事件、GTI、housekeeping 和探测器选择必须按一致时间框架对齐；重心校正适用于某些计时分析，却不能直接混入响应计算；管线可能生成形式正确但科学错误的文件 | 固定 HEASoft/CALDB 产生参考产物；另用独立区间算法检查 GTI 与曝光、精确行选择和时间变换。对响应数组校准公开容差，按新观测重跑候选入口，接受有效的等价科学产物 | 环境大、校准依赖复杂；若只让 Agent 按文档改一个参数，可能很容易。必须先完成独立数值核验，不能只用同一工具与自身比较 |
| DART 历史海啸记录的去潮与跨站重建 | NOAA 2011 东北日本海啸的实测记录、公开潮汐与残差产品 | 15 分钟、1 分钟、15 秒采样共存；时间基准、单位和潮汐相位；不等间隔记录不能简单当等间隔 FFT；应交付可重跑的数值管线 | 用官方拟合潮汐和残差作隐藏参考，独立检查时间轴、单位、恒等式及谱/波幅误差；容差需按公开方法和多种合法算法预先标定 | 发布文件含答案列，输入必须按可追溯列选择去除。不能把复现官方离线潮汐拟合说成仅凭震前数据的因果预报；若只做读表减法会太简单 |
| GW170817 多探测器重分析 | GWOSC 实测校准应变、数据质量信息、公开 glitch 去除版本与 PSD | 短暂仪器 glitch、噪声谱估计、滤波边缘、时间与采样对齐；单探测器的强峰并不自动构成一致信号 | 两条独立数值实现交叉验证选定处理；检查校准应变、PSD、SNR 时序及探测器间时延；保留非事件窗口对照；公布数值容差，不能只判最终事件时间 | 著名事件与公开教程易被背答案；不同物理管线结果不完全相同。必须明确选定的数据发布与分析约定，完整数值重分析的成本比基础去潮高 |

### NICER 的来源和边界

- [真实数据归档及校准入口](https://heasarc.gsfc.nasa.gov/docs/nicer/nicer_archive.html)
- [NASA 明确记录的响应计算常见问题](https://heasarc.gsfc.nasa.gov/docs/nicer/analysis_threads/nicerarf-common-problems/)
- [时间定义](https://heasarc.gsfc.nasa.gov/docs/nicer/analysis_threads/time/)
- [HEASoft 代码与下载](https://heasarc.gsfc.nasa.gov/docs/software/lheasoft/download.html)
- [NICER 校准数据](https://heasarc.gsfc.nasa.gov/docs/heasarc/caldb/nicer/)

NASA 文档明确说明响应工具的输入应保持未重心校正的时间系统，混用可能错误匹配数据，而且有时会产生看似有效的响应文件。这里是官方记录的真实工作流误用，不代表 NASA 软件存在未修复缺陷。若构建错误起始管线，应声明错误管线由任务作者设置。完整 HEASoft 与 CALDB 尚未在当前任务环境验证，不能把依赖风险转成模型失败。

### DART 的来源和答案泄露边界

- [NOAA 原始发布页及逐站下载](https://www.ngdc.noaa.gov/hazard/dart/2011honshu_dart.html)
- [官方事件研究页](https://nctr.pmel.noaa.gov/honshu20110311/)
- [21418 站公开观测与派生数据](https://www.ngdc.noaa.gov/hazard/data/DART/20110311_honshu/dart21418_20110301to20110320_meter.txt)
- [21418 站潮汐分析产品](https://www.ngdc.noaa.gov/hazard/data/DART/20110311_honshu/21418_20090709to20110713_tides.txt)

官方页面列明观测、拟合潮汐与残差，统一产品以米水柱发布。它不是未经处理的传感器二进制。网页工具已读取样本列和相关元数据，但本地批量下载曾遇到连接重置，未完成数据包校验。需要冻结下载与许可、记录原文件哈希及列裁剪脚本，并对多个站点复现参考，才可决定正式选用。完整参考列不能进入作答工作区，单个公开答案也不能成为唯一判据。

### GWOSC 的来源和边界

- [GW170817 事件与数据入口](https://gwosc.org/eventapi/html/event/GW170817/)
- [GWTC-1 版本及 glitch 文档](https://gwosc.org/GWTC-1/)
- [数据许可与署名](https://gwosc.org/acknowledgement/)

官方明确 L1 的该事件附近有强 glitch，提供特殊去除版本，并说明不同发布可能有校准与清理差异。数据为 CC BY 4.0。只取校准应变和必要数据质量产品，不处理网站提供的音频。尚未构建模板和独立参考计算。

### 初步排除的方向

MAST Kepler 是真实公开观测，但普通凌星筛查与现有 [tess-transit-vetting](https://github.com/harbor-framework/terminal-bench-science/blob/main/tasks/physical-sciences/astronomy/tess-transit-vetting/instruction.md) 结构相近。USGS Landsat 数据也真实，但已有 [landsat-disturbance-events](https://github.com/harbor-framework/terminal-bench-science/blob/main/tasks/earth-sciences/environmental-sciences/landsat-disturbance-events/instruction.md)。本轮不以换观测目标或换灾害地点的方式改写这两种题。

## 建议与进入实现的条件

优先比较 NICER 与 DART。NICER 有最直接的真实工作流误用依据、文件级产物和成熟工具，但独立判分及环境准备更重。DART 更轻量、官方参考产品齐全，但必须先解决参考方法复现、答案列泄露和难度是否仅剩读表的问题。GWOSC 保留为备选。当前没有证据保证任何候选能拉开 GPT 与 ds1017。

正式选择前，先核实来源、再分发条件、冻结数据和依赖、独立复现参考结果、校准合法算法的容差、比较已公开任务结构，再用错误科学管线与空答确认判分。语义与验收应在看模型答案前冻结。同预算的独立试做若全部通过，应检查任务规模与工作流是否过于简化；不得靠未公开步骤或不合理时间限制压低通过率。

## S1 真实 issue 的来源要求

当前 S1 是自建事故，没有真实 issue → 修复前 commit → 复现 → 修复提交的完整链。此前将其真实性评价为高，依据不充分。后续软件工程题优先从可追溯 issue 和维护者验证开始，并核查是否已经进入其他公开基准。

检索到的起始线索包括 [VS Code #114656](https://github.com/microsoft/vscode/issues/114656)（异步编辑竞态）、[#77735](https://github.com/microsoft/vscode/issues/77735)（编辑与重命名顺序导致修改丢失）、[#146964](https://github.com/microsoft/vscode/issues/146964)（创建与编辑非空已打开文件）。这些仅是线索，没有完成修复 commit、可构建基线、重复题排查或复现，不据此宣称可以直接出题。未改动当前 S1。

## 白卷与原始分项审计

见 BLANK-CONTROLS.md。正式二元 reward、完整场景通过数、结构性分项和相对起始程序的改进应分开。存在不充分的原始分项，并不等于正式 verifier 给白卷满分。
