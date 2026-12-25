# Agent 配置与实验运行时

[matched.json](matched.json) 固定 Mini-SWE-agent 2.4.6、1,000 步、12 小时、每次 max_tokens=128000、Bash 120 秒和 SDK 重试 0。DeepSeek 请求 adaptive thinking、effort=max，服务返回标识须为 deepseek-v4.1-flash-1017。

[harness/agents.py](../harness/agents.py) 提供当前任务适配器，[mini_agent.py](../harness/mini_agent.py) 保存循环与日志连接，[model_gateway.py](../harness/model_gateway.py) 保存请求格式、原始签名处理及用量统计。系统指令保留在源文件中。

[evaluated-runtime-source.tgz](evaluated-runtime-source.tgz) 归档本批真实试做实际使用的作者侧运行器及判分源码，包含 SOURCE-SHA256.json。二进制数据通过固定哈希关联当前任务输入，认证信息位于宿主。

安装 `requirements-agent.txt` 后，使用 README 的 Harbor 命令并将 Agent 名称换为 `harness.agents:SoftwareMiniSWE` 或 `harness.agents:ScienceMiniSWE`。控制验收只需 requirements.txt。

当前适配器可直接准备本批实际使用的 Mini-SWE 源码：

```sh
python3.12 -m harness.prepare_agent
export PYTHONPATH="$PWD:$PWD/vendor/mini-swe-runtime"
```

源码归档、逐文件哈希和原包许可文件一并保留。harness.evaluate 会自动核对并选择这份运行时。
