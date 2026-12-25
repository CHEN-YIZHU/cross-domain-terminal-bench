"""Extract the two report figures from the authoritative per-task workflows."""

from pathlib import Path
import re

ROOT=Path(__file__).resolve().parents[1]
FIGURES=ROOT/'figures'


def main():
    FIGURES.mkdir(exist_ok=True)
    source=(ROOT/'authoring/WORKFLOW.md').read_text()
    diagrams=re.findall(r'```mermaid\n(.*?)\n```',source,re.S)
    if len(diagrams)!=2:
        raise ValueError('Expected one workflow per task')
    for name,title,diagram in zip(('fsspec-task-workflow','nicer-task-workflow'),
                                  ('真实仓库历史缺陷合成流程','NICER 真实观测任务合成流程'),diagrams):
        (FIGURES/(name+'.mmd')).write_text(diagram+'\n')
        description='从真实来源、任务合成到独立验收与模型试做；各步骤状态见 authoring/WORKFLOW.md。'
        (FIGURES/(name+'.md')).write_text('# '+title+'\n\n'+description+'\n\n```mermaid\n'+diagram+'\n```\n')
        print(name)


if __name__=='__main__':
    main()
