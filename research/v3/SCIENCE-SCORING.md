# NICER 计时题评分审查

Terminal-Bench-Science 要求 Harbor 正式 reward 为二元值，允许在诊断日志中记录分项结果。参考解必须得 1，NOP 必须得 0。官方指南将独立实现、灵敏度分析和契约测试列为可留存的判分证据，并要求通过作答轨迹区分科学难度与题面或环境缺陷。[正式评分规范](https://github.com/harbor-framework/terminal-bench-science/blob/main/CONTRIBUTING.md#3-run-the-oracle-agent) · [官方贡献指南](https://github.com/harbor-framework/terminal-bench-science/blob/main/CONTRIBUTING.md)

TBS-061 的公开任务分析展示了一种真实工作流。两个年份的 ASTER 影像用于重建高程，冰川外稳定地表及 ICESat-2 测高用来独立校准，最后估算冰川变薄和质量损失。对 NICER 的启发是把校准与科学目标分别验证，并评估跨观测的泛化。该冰川任务的题面、数据和测试未进入 NICER。[Task-Level Analysis §2.2.2](https://arxiv.org/html/2612.11203v1#S2.SS2.SSS2)

## V3 判分

Agent 交付 `/app/analyze.py`。独立 verifier 在原始数据上运行公开配置和两个隐藏配置，检查实际产物。三个配置各六项，全部通过得 1。

| 分项 | 判分依据 |
|---|---|
| 格式 | NPZ 键、形状、数值类型和有限性 |
| 筛选 | 原始事件行精确匹配，TT GTI 裁剪端点绝对误差不超过 0.1 微秒 |
| 质心时间 | 所有事件及 GTI 端点相对独立 PINT 时间映射的最大绝对误差不超过 5 微秒 |
| 周期搜索 | 整条两谐波统计量栅格在数值容差内，峰值索引正确 |
| 折叠计数 | 给定可用的交付时钟，能段与相位的计数矩阵逐格匹配 |
| 相位曝光 | GTI 时钟先满足容差，再与逐相位边界积分比较，每格绝对误差不超过 50 微秒 |

题面定义的事件筛选、时间参考系、周期搜索、计数及积分是判分依据。参考解的 Astropy 几何和 verifier 的 PINT 映射独立实现，在三组配置上约 21 纳秒内一致。计数从候选自身可用的时间轴复算，所以容差内的时钟差异不会仅因个别光子落在相位边界而被误杀。格式不合格时后续指标不会独立验证，曝光也依赖 GTI 时钟。分项数量代表覆盖范围，解释失败时应沿输入依赖回看。白卷无交付，科学计算未执行，正式为 0。[题面](../../tasks/nicer-crab-timing/instruction.md) · [判分代码](../../tasks/nicer-crab-timing/tests/grade.py) · [独立核验](VALIDATION.md)

## 覆盖与区分度

三组正式配置都源于观测 1013010101。另用同一批真实数据回放了负相位历元、跨越 4,220 秒轨道采样间隔和窄于一个脉冲周期的窗口。Oracle、通过的 GPT-6.2 与 DeepSeek 1017 交付均通过额外配置。额外案例没有产生新的模型区分，也不属于正式成绩。[补充回放](../../runs/evidence/v3/diagnostics/coverage-audit)

下一版可将科学目标设为多次 NICER 观测的联合频率和频率漂移估计，并用独立留出观测检验预测残差。需先真实归算所有观测，检查频率步长、跨日周数能否辨识、轨道覆盖及信号强度。若多个相位解在真实数据上不可辨识，题面要提供足够先验，或以预测指标接纳等价解。科学证据应包括校准残差、频率与漂移估计、留出观测相位残差，以及与独立工具的容差和灵敏度对照。V3 官方评分仍使用冻结的三个配置。[NASA NICER 计时流程](https://heasarc.gsfc.nasa.gov/docs/nicer/analysis_threads/bary_corr_phase_resolved_spectra/)
