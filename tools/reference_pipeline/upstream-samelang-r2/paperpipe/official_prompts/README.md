# SWE-sweep 官方 prompt 核验与归档（2026-11-07）

来源：https://swesweep.com/paper ，附录 E；官方网站 https://swesweep.com/prompt/ 。PDF SHA 和官方仓库检查版本见 manifest.json。

| 环节 | 官方原文 | 本批使用约定 |
| --- | --- | --- |
| bug PR 预筛 | E.2.1 / is_bug_lm | 未来执行该预筛时使用官方 system/user 模板 |
| 单一根因 | E.2.2 / is_single_bug | 质量阶段使用官方原文 |
| 仓库内可发现性 | E.2.3 / is_discoverable_bug | 质量阶段使用官方原文 |
| 测试合理性 | E.2.4 / appropriate_tests | 质量阶段使用官方原文 |
| 原有测试预期保留 | E.2.5 / preserves_existing_test_expectations | 质量阶段使用官方原文 |
| 盲审分析、预期支持、跨缺陷兼容性 | E.3.1—E.3.3 | 单独归档，保留各自盲输入约束；不混入一般质量审核 |
| 无提示评测 agent | E.1 / 官网 Inference prompt | 供后续学生评测使用 |
| agent 补丁迁移 | B.5 描述方法 | 已检查的公开论文与仓库中未找到完整迁移 prompt，当前 Harbor 迁移指令继续标记为本地实现 |
| 运行异常 / 基础设施 / 真正 F2P 判定 | B.1 的执行条件 | 未找到官方分类 prompt；继续通过原始执行、报告、测试节点与 F2P 对照判定 |

当前十库任务只执行第一阶段的历史快照比较与可测试镜像交付。该阶段没有正在运行的 E.2 质量审核调用；本次注册下游使用约定和可执行模板加载器，不把它描述成已执行的官方审核。原生 Harbor 在途任务沿用冻结输入。

下游质量阶段的四项 rubric 分开使用官方模板，每项保留用户指定的同一个 DeepSeek 模型、两份独立审核；该模型组合属于用户指定，与论文的多模型 panel 不同。模板正文不增减判断标准。模型响应结构通过 API schema 约定，模型调用仍沿用固定 1 秒、最多 200 次临时错误重试。

每份 prompt 同时保留 PDF 提取文本与可执行模板。只移除独立页码、将 Jinja 标签内的 PDF 弯引号恢复为 ASCII 分隔符，变换可复验；原文中的措辞和拼写保留。`official_prompts.messages()` 校验资产 SHA，严格要求输入字段，返回原始 system、渲染 user 和请求来源哈希，不调用模型。

将官方质量 prompt 纳入后续环节不会自动修复现有运行错误归类；后者需要针对真实日志修正规则并复验。
