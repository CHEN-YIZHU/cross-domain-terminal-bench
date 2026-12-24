# 报告排版

根目录的 `REPORT.md` 是当前评审正文。`site/index.html` 可以直接在本地浏览器打开，用批次选择器查看逐次成绩和检查分组。旧版 `REPORT.tex` 和 `REPORT.pdf` 保留 V3 基线排版。当前评审使用独立的 PDF 文件名。

网页的 [造题流程区域](site/index.html#workflow) 和评审 PDF 首页均收录原始流程图。[2486×2004 PNG](site/workflow.png)

```bash
python3 harness/render_report.py REPORT.md report/REPORT-REVIEW.tex --edition review
xelatex -interaction=nonstopmode -halt-on-error -output-directory=report report/REPORT-REVIEW.tex
python3 harness/finish_report.py report/REPORT-REVIEW.pdf
```

TeX Live 需要 ctex、Fandol 中文字体、TikZ、hyperref、booktabs 和 fancyhdr。此步骤只用于报告，不参与 ./run.sh，任务及模型判分没有 TeX 依赖。

部分 XeTeX 安装不会给 Fandol CID 字体嵌入 ToUnicode。最后一步使用 pypdf 和随包保留完整 Adobe 许可的 Adobe-GB1-UCS2 映射，补全可复制与检索的中文文本。字体图形保持原样。该映射来自 TeX Live 的 Adobe mapping resources，版权与再分发条件保留在文件开头。交付前核对 PDF 版式与中文文本抽取。
