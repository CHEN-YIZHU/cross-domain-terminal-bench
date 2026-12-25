# 当前替换与验收状态

当前 tasks 仅有 fsspec-repository-repair 与 nicer-archive-timing。run.sh 已改用 harness.current，旧任务与旧运行模块已清理。尚未提交 Git。

软件题联合参考补丁第一次普通提交为 98/99，DataFileSystem 组合兼容性修复后，在原镜像普通判分路径两次达到 99/99。加固后的判分链路仍需完整通过。判分已关闭专用 marker，要求必需 F2P/P2P 节点完整，并将候选测试进程降权。生产代码操纵 pytest 属于范围外修改。

已确认 Harbor 显式 verifier image 会跳过本地 tests 上传。SoftwareRLE 和 OfflineDocker 已加显式部署、哈希校验与 verifier-inputs.json 回执，Harbor 后续会清空 verifier 日志目录，回执改在 test.sh 执行时验证并生成。RLE 传输后 /tmp 曾变为 0755，已恢复 1777，并为测试结果分配独立的降权用户目录。

原软件题模型批次的 worker 阻止 socket()，pytest_rerunfailures 插件及本地 HTTP 测试受影响，整批撤出能力比较。原始日志留存；旧 DS 第二条在 2026-12-25 04:14 UTC 被有记录地中止。新 worker 使用 RLE 禁公网策略并保留本地 sockets，启动前验证真实回环和完整公共原生基线。RLE 不支持新的 net namespace，禁止公网与 Docker network none 的边界分别记录。

NICER 的原冻结批次继续运行：/dev/shm/nicer-archive-science-path-jgei5nwd/models，GPT 两条有效均为 1、75/75，分别 474.962 和 350.646 秒。DS 第一条已有效完成：1、75/75、6343.147 秒、493 步；第二条运行中。有效日志已收集至 runs/evidence/nicer-archive-models。

本轮自有开发目录：/home/disk3/chenyizhu/tb-current-acceptance-jZOm0c。repo 与 final-repo 为早期诊断批次，验证了旧镜像 marker 入口仍会得 1；完整结果必须按实际 deployed tests 区分。当前验收目录为 portable-repo，会话 tb-current-portable-run-sh；受门禁保护的软件模型控制器会话 tb-software-portable-models。旧诊断批次已按 cancellation 回执中止，保留各次故障。独立临时 verifier 预检会话 tb-worker-permission-diagnostic 使用公开原生测试定位首个环境问题。

固定预算：mini-SWE-agent 2.4.6，每次 1000 步、12 小时、max_tokens=128000、Bash 120 秒、SDK retries=0。harness.evaluate 在精确控制与运行时哈希门禁通过后才调用模型。宿主私有认证路径保存在机器环境，凭据不进入仓库。

判分内部边界：控制程序、隐藏材料和 reward 由 root 保护，候选 pytest 子进程为 UID 65534。当前直接测试框架篡改由公开范围规则和静态检查拒绝；任意 Python 与 pytest 仍处于同一子进程解释器，静态审计不构成对所有恶意程序的完备隔离证明。

独立 verifier 公开原生预检已通过：1809 passed、63 skipped、2 xfailed、7 deselected，102.98 秒；原始输出在 runs/evidence/evaluation-status/software-native-preflight.json。固定评分门禁仍绑定原先 1808 个 passing 节点。

当前交付工作区已迁移为 /Users/yzchen/Documents/Codex/2026-12-23/cross-domain-terminal-bench。GitHub 私有仓库同名；保留今天的开发提交并移除更早的合并祖先。
完整审计和干净 clone 已均退出 0。按最新要求，软件题切换完整源 YAML；简化系统提示批次通过 PROFILE-SWITCH.json 有记录地停止，首条 GPT 正常完成 17/99、0.1717，其余中止记录单列。NICER 冻结批次继续运行。
