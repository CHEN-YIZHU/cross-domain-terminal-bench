# Agent 配置与实验运行时

[matched.json](matched.json) 固定 Mini-SWE-agent 2.4.6、1,000 步、12 小时、每次 max_tokens=128000、Bash 120 秒和 SDK 重试 0。DeepSeek 请求 adaptive thinking、effort=max，服务返回标识须为 deepseek-v4.1-flash-1017。

[harness/agents.py](../agents.py) 提供当前任务适配器，[mini_agent.py](../mini_agent.py) 保存循环与日志连接，[model_gateway.py](../model_gateway.py) 保存请求格式、原始签名处理及用量统计。系统指令保留在源文件中。

[science-runtime-source.tgz](science-runtime-source.tgz) 归档 NICER 有效试做实际使用的运行器源码。[software-runtime-source.tgz](software-runtime-source.tgz) 归档fsspec 简化系统提示基线的冻结运行器、任务与判分源码。两份均包含 SOURCE-SHA256.json；固定镜像和二进制科学数据按任务输入哈希关联。认证信息位于宿主。

安装 `../../requirements-agent.txt` 后，使用 README 的 Harbor 命令并将 Agent 名称换为 `harness.agents:SoftwareMiniSWE` 或 `harness.agents:ScienceMiniSWE`。控制验收只需 requirements.txt。

当前适配器可直接准备本批实际使用的 Mini-SWE 源码：

```sh
python3.12 -m harness.prepare_agent
export PYTHONPATH="$PWD:$PWD/vendor/mini-swe-runtime"
```

源码归档、逐文件哈希和原包许可文件一并保留。`./run.sh` 的 matched-mini 模式会自动核对并选择这份运行时。

[fsspec-mini-swe.yaml](fsspec-mini-swe.yaml) 是本轮正式重跑使用的Agent 配置，含 Agent、模型观察/格式错误模板和环境参数。来源与适配清单见 [fsspec-mini-swe.source.json](fsspec-mini-swe.source.json)。系统路径替换为 /filesystem_spec，并保留已公开的离线环境说明；1000 步、12 小时、Bash 120 秒预算保持固定。

[software-full-yaml-runtime-source.tgz](software-full-yaml-runtime-source.tgz) 固定本轮正式软件题试做实际使用的完整运行器源码；对应结果见 [正式试做记录](../../runs/evidence/full-yaml/README.md)。

GPT 当前请求层允许最多 2 次额外尝试，等待 2 秒、8 秒，覆盖 408、429、5xx、网络断连和不完整响应流；DeepSeek 请求层重试为 0，SDK 重试仍为 0。每次请求沿用相同上下文和 128000 输出预算，重试耗时计入原始 12 小时期限。正常作答、鉴权及模型身份错误均不重试。`transport-events.jsonl` 保留逐次原始响应事件和签名，已报告的失败请求用量累计，未报告部分不估算。历史轨迹按原冻结配置解释。
