"""Build a review index from the archived observations (never import model code)."""
import json
import sys
from pathlib import Path

base = Path("runs/evidence/v2")
rows = [json.loads(s) for s in (base/"trials.jsonl").read_text().splitlines()]
lines = [
    "# V2 逐次交付",
    "",
    "每行一次独立会话。ID 链接到轨迹、候选包及判分日志所在目录。首过轮次只统计终端命令结束时实际观察到的提交包。回退指曾经全过，后续快照又有失败。过程指标不计入正式成绩。用量和有重叠的分项详见 [原始索引](trials.jsonl)。",
]
for phase, label in (("pilot","探索"),("confirm","1214 确认"),("ds1017","ds1017 指定版本复测")):
    for task, name in (("notebook-rebase","S1"), ("settlement-desk","F1")):
        lines.extend(["",f"## {label} · {name}", "",
            "| 模型 | ID | 正式 | 逐例通过 | 轮次 | 工具调用 | 包变更 | 首过轮次 | 回退 | Agent 秒 | 停止 |",
            "|---|---|---:|---:|---:|---:|---:|---:|---|---:|---|"])
        for row in sorted(rows,key=lambda d:(d["model"]!="gpt-6.1-sol",d["run"],d["trial"])):
            if (row["phase"],row["task"]) != (phase,task):
                continue
            model = "GPT" if row["model"] == "gpt-6.1-sol" else ("DeepSeek ds1017" if "1017" in row["model"] else "DeepSeek 1214")
            link = f'[{row["trial"].split("__")[-1]}]({row["run"]}/evaluated/{row["trial"]}/)'
            ok = row["valid"]
            cols = [model,link,int(row["score"]) if ok else "无效",
                    f'{row["passed"]}/{row["total"]}' if "passed" in row else "—",
                    row["turns"],row["calls"],row.get("snapshots","—"),row.get("first_turn") or "—",
                    ("是" if row["regression"] else "否") if row.get("first_turn") else "—",
                    round(row["agent_seconds"],1),row["stop"] or "—"]
            lines.append("| "+" | ".join(map(str,cols))+" |")
text = "\n".join(lines)+"\n"
table = base/"SESSIONS.md"
if sys.argv[1:] == ["--check"]:
    if table.read_text()!=text:
        sys.exit("session table differs from index")
    print("Verified",table)
else:
    table.write_text(text)
