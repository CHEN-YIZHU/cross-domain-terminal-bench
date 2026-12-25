# SWE-sweep 造题 pipeline 的独立源码副本

按委托要求，只读复制 sunyuxuan03 的 samelang-r2 release。原目录没有写入、修改、启动、暂停或清理操作。

来源：

```
/root/paddlejob/pfsl3-root/sunyuxuan03/sunyuxuan03/swe-seed-mechanism-transfer-20261120-samelang-r2/releases/samelang-r2
```

`swe-sweep-samelang-r2-upstream/` 含 mtnative、paperpipe、remote 工具、官方提示及模板，共 89 个源码文件、752,525 字节。文件内容逐一与 `SOURCE_MANIFEST.json` 的 SHA-256 核对通过，57 个 Python 文件经 Python 3.12 语法解析。归档 SHA-256：

```
fb0dd6455d63f9f9e74f71cefb631958ac851db5d41efc750dffb106e558913d
```

未复制凭据、运行配置、任务包、种子缺陷、模型轨迹、数据库、实验产物、依赖缓存或生产队列。源码中的历史路径和默认值原样保留以便内容校验；这些只是参考，不能直接作为本项目的运行配置。目前未导入或执行上游程序。

主要入口：

- mtnative/drive.py：targets、env、map、bug、compose、package、validate、chain。
- mtnative/bug.py：作者生成、健康/缺陷对照、原测试回归、Oracle 和空补丁验证。
- mtnative/compose.py：多缺陷组合和交互验证。
- mtnative/package.py：Harbor 任务打包。
- mtnative/validate.py：打包后验证。
- paperpipe/cli.py：论文历史 issue–PR 收集路线的命令入口。
- paperpipe/prebuilt_delivery.py：预构建交付流程。

本项目使用副本时，先建立自己的输出根目录、凭据引用、资源范围和运行配置。保留本目录的原样副本作比较基准，适配和修复另行提交；不调用 sunyuxuan03 的控制入口，不连接其队列、状态数据库或看板。

人工构造或机制迁移是一种可用的造题方法，不因其非上游 issue 而自动不合格。正式任务需要如实披露人工来源、用目标仓库已有契约证明缺陷、独立验证，并满足不得照搬或改写公开基准任务的要求。参考某个既有任务与采用生成工具是两个独立决定。当前两道正式任务位于 tasks/；旧版本任务与轨迹已从交付工作区清理，既有 Git 历史保留。

参考工具的源码校验与本项目实际运行分别记录。本项目的独立 Harbor/RLE 控制及两模型各两次有效试做见 runs/evidence。
