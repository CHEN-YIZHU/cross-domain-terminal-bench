# 报告排版

REPORT.md 为任务要求的正式正文。REPORT.tex 由同一正文生成，PDF 用 XeLaTeX 排版。流程图与 Markdown 的 Mermaid 对应，将修复循环用图下注释表达。每次正文修改后重新生成并编译。

```bash
python3 harness/render_report.py REPORT.md report/REPORT.tex --edition V3
xelatex -interaction=nonstopmode -halt-on-error -output-directory=report report/REPORT.tex
xelatex -interaction=nonstopmode -halt-on-error -output-directory=report report/REPORT.tex
python3 harness/finish_report.py report/REPORT.pdf
```

TeX Live 需要 ctex、Fandol 中文字体、TikZ、hyperref、booktabs 和 fancyhdr。此步骤只用于报告，不参与 ./run.sh，任务及模型判分没有 TeX 依赖。

部分 XeTeX 安装不会给 Fandol CID 字体嵌入 ToUnicode。最后一步使用 pypdf 和随包保留完整 Adobe 许可的 Adobe-GB1-UCS2 映射，补全可复制与检索的中文文本。字体图形保持原样。该映射来自 TeX Live 的 Adobe mapping resources，版权与再分发条件保留在文件开头。交付前核对 PDF 版式与中文文本抽取。
