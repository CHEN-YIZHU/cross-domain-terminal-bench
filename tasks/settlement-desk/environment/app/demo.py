import json
from pathlib import Path

from desk.settle import settle

book = {p.name:p.read_bytes().decode() for p in Path("data").glob("*.csv")}
result = settle(book)
print(json.dumps(result, indent=2))


def guaranteed(tree):
    if "pay" in tree:
        return sum(tree["pay"].values())
    return min(guaranteed(b["then"]) for b in tree["branches"])


print("Claimed worst payment (expected 55000):", guaranteed(result["plan"]))
print("This only reports your claim. Check the evidence and every answer independently.")
