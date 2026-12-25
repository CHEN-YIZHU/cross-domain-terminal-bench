# NICER 真实观测任务合成流程

从真实来源、任务合成到独立验收与模型试做；各步骤状态见 authoring/WORKFLOW.md。

```mermaid
flowchart TB
  A["NASA 真实事件、轨道与 GTI<br/>固定来源 URL、哈希和子集规则"]
  B["审查身份、事件校准级别和轨道覆盖<br/>接纳四次训练观测，去除重复下载"]
  C["公开筛选与输出契约<br/>GTI ∩ 请求窗口、PI、探测器"]
  D["参考分析<br/>Astropy 显式质心改正与相干搜索"]
  E["独立验证<br/>PINT 时钟、原始行复算、曝光积分"]
  F["核验统一频率与漂移、相位曝光<br/>开发留出观测与科学等价解"]
  G["Harbor / RLE 隔离控制验收<br/>Oracle、白卷、错误解、等价解"]
  H["通过后冻结数据、题面与判分<br/>同预算 GPT / deepseek-v4.1-flash-1017 各两次试做"]
  I["逐层分析选择、时钟、拟合和预测<br/>依据有效轨迹判断难度与区分度"]
  A --> B --> C
  C --> D --> F
  C --> E --> F
  F --> G --> H --> I
  F -->|数据不足以支持目标| C
  G -->|错误解通过或等价解失败| C
  classDef done fill:#edf5fb,stroke:#356580,color:#142c3a
  classDef active fill:#fff4dd,stroke:#ad7725,color:#5e421a
  classDef pending fill:#f5f5f5,stroke:#7c8790,color:#4c565e,stroke-dasharray:5 4
  class A,B,C,D,E,F,G done
  class H active
  class I pending
```
