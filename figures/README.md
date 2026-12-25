# 报告中的任务合成流程图

REPORT.md 直接嵌入两个 PNG。每图同时保留可缩放 SVG、Mermaid 原文及 Markdown 预览。

内容源为 [authoring/WORKFLOW.md](../authoring/WORKFLOW.md)。更新内容后先运行以下命令导出两个源文件。

```sh
python3 authoring/render_workflows.py
```

使用 Mermaid CLI 11.12.0 渲染，例子如下。若已有 Chrome，可设置 `PUPPETEER_EXECUTABLE_PATH` 并以 `PUPPETEER_SKIP_DOWNLOAD=true` 避免重复安装浏览器。评审复跑任务无需安装绘图依赖。

```sh
npx --yes --package @mermaid-js/mermaid-cli@11.12.0 mmdc \
  -i figures/fsspec-task-workflow.mmd -o figures/fsspec-task-workflow.png \
  -c figures/mermaid-config.json -b white -w 1600 -s 2
npx --yes --package @mermaid-js/mermaid-cli@11.12.0 mmdc \
  -i figures/nicer-task-workflow.mmd -o figures/nicer-task-workflow.png \
  -c figures/mermaid-config.json -b white -w 1600 -s 2
```

将输出后缀改为 `.svg` 可重建 SVG。图中文字与颜色分别标记已完成、进行中和待执行步骤，不把升级候选的计划当作已完成结果。
