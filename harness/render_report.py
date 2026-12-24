"""Render REPORT.md with XeLaTeX. Task evaluation has no TeX dependency."""
from pathlib import Path
import argparse
import re

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('source', type=Path)
parser.add_argument('output', type=Path)
parser.add_argument('--edition', choices=['V2', 'V3', 'review'], default='V2')
args = parser.parse_args()

def escape(text):
    mapping = {'\\': r'\textbackslash{}', '&': r'\&', '%': r'\%', '$': r'\$', '#': r'\#', '_': r'\_', '{': r'\{', '}': r'\}', '~': r'\textasciitilde{}', '^': r'\textasciicircum{}'}
    return ''.join(mapping.get(ch,ch) for ch in text)

def inline(text):
    out = []
    for part in re.split(r'(\[[^\]]+\]\([^)]+\)|`[^`]+`|\*\*[^*]+\*\*)',text):
        link = re.fullmatch(r'\[([^\]]+)\]\(([^)]+)\)', part)
        if link:
            label,url = link.groups()
            if args.edition == 'review' and not url.startswith('https://'):
                out.append(escape(label))
                continue
            if not url.startswith('https://'):
                repo = 'terminal-bench-v3' if args.edition == 'V3' else 'cross-domain-harbor'
                url = f'https://github.com/CHEN-YIZHU/{repo}/blob/main/{url}'
            out.append(r'\href{'+escape(url)+'}{'+escape(label)+'}')
        elif part.startswith('`'):
            out.append(r'\texttt{'+escape(part[1:-1])+'}')
        elif part.startswith('**'):
            out.append(r'\textbf{'+escape(part[2:-2])+'}')
        else:
            out.append(escape(part))
    return ''.join(out)

preamble = r'''\documentclass[UTF8,fontset=fandol,zihao=5,a4paper]{ctexart}
\usepackage[margin=21mm,headheight=14pt]{geometry}
\usepackage{booktabs,graphicx,hyperref,tikz,fancyhdr}
\usetikzlibrary{arrows.meta,positioning}
\hypersetup{colorlinks=true,urlcolor=blue!45!black,linkcolor=blue!45!black,pdftitle={跨领域 Terminal-Bench 任务构建报告}}
\linespread{1.22}\setlength{\parskip}{3pt}
\setlength{\emergencystretch}{3em}
\pagestyle{fancy}\fancyhf{}\fancyhead[L]{跨领域 Terminal-Bench · V2}\fancyhead[R]{实验与任务质量报告}\fancyfoot[C]{\thepage}
\ctexset{section={format=\large\bfseries,beforeskip=12pt,afterskip=5pt}}
\begin{document}
'''
workflow = r'''
\begin{center}
\begin{tikzpicture}[node distance=5mm and 3mm,box/.style={draw=blue!40!black,fill=blue!3,rounded corners=2pt,text width=32mm,minimum height=10mm,align=center,font=\small},arr/.style={-{Stealth},draw=blue!55!black}]
\node[box](a){冻结 V1 基线};
\node[box,right=of a](b){真实事故与损失};
\node[box,right=of b](c){合同与遗留工作区};
\node[box,right=of c](d){独立参考解与判分};
\node[box,below=of d](e){手算、穷举与正负例};
\node[box,left=of e](f){Oracle、NOP、隔离};
\node[box,left=of f](g){冻结任务与预算};
\node[box,left=of g](h){独立探索与确认};
\node[box,below=of h](i){归档与逐快照重放};
\node[box,right=of i](j){最小反例与归因};
\node[box,right=of j](k){全新克隆断网验收};
\node[box,right=of k](l){逐阶段提交与交付};
\foreach \x/\y in {a/b,b/c,c/d,d/e,e/f,f/g,g/h,h/i,i/j,j/k,k/l}{\draw[arr](\x)--(\y);}
\end{tikzpicture}
\end{center}
缺陷修复回到合同与实现，任务语义变更后重新冻结并试做。
'''
if args.edition == 'V3':
    preamble = preamble.replace('· V2', '· V3')
    for old, new in {
        '冻结 V1 基线': '选择真实来源',
        '真实事故与损失': '核对公开基准',
        '合同与遗留工作区': '钉住基线和契约',
        '独立参考解与判分': '两题独立实现',
        '手算、穷举与正负例': '独立参考和手算',
        'Oracle、NOP、隔离': '离线 Oracle 和对照',
        '独立探索与确认': '同预算独立作答',
        '归档与逐快照重放': '保留会话与产物',
    }.items():
        workflow = workflow.replace(old, new)
elif args.edition == 'review':
    preamble = preamble.replace('· V2', '· 任务评审')
    preamble = preamble.replace(r'\begin{document}', r'''
\ctexset{
  subsection={format=\normalsize\bfseries,beforeskip=10pt,afterskip=3pt},
  subsubsection={format=\small\bfseries,beforeskip=5pt,afterskip=2pt}
}
\setlength{\parindent}{0pt}
\begin{document}
''')
lines = args.source.read_text().splitlines()
parts = [preamble]
i = 0
while i<len(lines):
    line = lines[i]
    if line.startswith('```mermaid'):
        while i<len(lines) and lines[i]!='```':
            i+=1
        parts.append(workflow)
    elif line.startswith('# '):
        parts.append(r'\begin{center}{\LARGE\bfseries '+inline(line[2:])+r'}\end{center}')
    elif line.startswith('## '):
        title = line[3:]
        if line.startswith('## S1 ') or (args.edition == 'review'
                                         and title in ('两道题的设计与判分', '试做结果与交付')):
            parts.append(r'\clearpage')
        parts.append(r'\section*{'+inline(title)+'}')
    elif line.startswith('### '):
        parts.append(r'\subsection*{'+inline(line[4:])+'}')
    elif line.startswith('#### '):
        parts.append(r'\subsubsection*{'+inline(line[5:])+'}')
    elif (figure := re.fullmatch(r'!\[([^\]]+)\]\(([^)]+)\)', line)):
        label, path = figure.groups()
        parts.append(r'\begin{center}'
                     r'\includegraphics[width=\linewidth,height=.65\textheight,keepaspectratio]{'
                     + escape(path) + r'}\par\smallskip{\small ' + inline(label) + r'}\end{center}')
    elif line.startswith('|'):
        rows=[]
        while i<len(lines) and lines[i].startswith('|'):
            cells=[c.strip() for c in lines[i].strip('|').split('|')]
            if not all(re.fullmatch(r'[-: ]+',c) for c in cells):rows.append(cells)
            i+=1
        n=len(rows[0])
        parts.append(r'\begin{center}\small\begin{tabular*}{\linewidth}{@{\extracolsep{\fill}}'+'l'*n+r'@{}}\toprule')
        for k,row in enumerate(rows):
            parts.append(' & '.join(inline(c) for c in row)+r' \\')
            if k==0:parts.append(r'\midrule')
        parts.append(r'\bottomrule\end{tabular*}\end{center}')
        continue
    elif line.strip():
        parts.append(inline(line)+r'\par')
    i+=1
parts.append(r'\end{document}')
args.output.parent.mkdir(parents=True,exist_ok=True)
args.output.write_text('\n'.join(parts)+'\n')
print(args.output)
