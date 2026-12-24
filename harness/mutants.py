import sys,pathlib
task=pathlib.Path('tasks',sys.argv[1]).resolve()
sys.path.insert(0,str(task/'tests'))
import judge
from guard import Wrong, package
s1=task.name.startswith('note')
root=task/'environment/app'
file='plugin.py' if s1 else 'settle.py'
bundle=package(task/'solution'/('inkbook' if s1 else 'desk'))
source=bundle[file[:-3]]
mutations=[
('reject-read-write', '    grouped = defaultdict(set)', '''    for _,_,rs in requests:
        for key,a,b in rs[1:]:
            if any(k==key and x<b and a<y for _,_,r in requests for k,x,y in r[:1]):
                raise ValueError
    grouped = defaultdict(set)'''),
('reject-empty-splice','if a != b or e["text"]:', 'if True:'),
('last-writer-wins','    out = []','''    grouped = {(*p,t):selected for p,(t,selected) in {k[:3]:(k[3],v) for k,v in grouped.items()}.items()}
    out = []''')
] if s1 else [
('allow-mixed-merchants','len({batches[b]["merchant"] for b in bundle}) == 1','True'),
('include-future-batch-holds','if x["batch"] not in batches or x["date"] > cut:', '''if x["date"] <= cut and x["batch"] not in batches and x["kind"] == "hold":
            closing[next(b["merchant"] for b in book["batches"] if b["id"] == x["batch"])] += x["cents"]
        if x["batch"] not in batches or x["date"] > cut:'''),
('dedup-by-amount','{x["id"]: x','{(x["batch"], x["kind"], x["cents"]): x'),
('omit-memo','if r["memo"] is not None','if False'),
('ignore-pool','and batches[b]["pool"] == group',''),
('ignore-lower-date','and batches[b]["date"] <= r["date"] <= end[b]','and r["date"] <= end[b]'),
]

if s1:
    mutations.extend([
        ("cell-wide-consent", "if exposed != selected or",
         "if exposed != set().union(*(vs for (k, *_), vs in grouped.items() if k == c)) or"),
        ("assume-base", 'f.get("revision", 0)', '0'),
        ("merge-before-reads", "    for tick in range(len(changes)+1):", """    seen = {}
    for f in fixes:
        seen.setdefault((f["view"],tuple(f["write"]),f["text"],f.get("revision",0)),f)
    fixes = list(seen.values())
    for tick in range(len(changes)+1):"""),
        ("omit-read", '[f["write"], *f["reads"]]', '[f["write"]]'),
    ])
else:
    mutations.extend([
        ("fixed-close", 'read("close")[0]["cutoff"]', '"2026-06-16"'),
        ("late-void", 'r["received"] <= cutoff', 'True'),
        ("resurrect-void", 'r["received"] <= cutoff', 'r["status"] != "void" and r["received"] <= cutoff'),
        ("fallback-future", 'r["received"] <= cutoff', 'r["date"] <= cutoff and r["received"] <= cutoff'),
        ("lexical-revision", 'int(latest[k]["revision"]) < int(r["revision"])','latest[k]["revision"] < r["revision"]')
    ])
for label,orig,alt in mutations:
    key = file[:-3] if orig in source else "ingest"
    assert bundle[key].count(orig)==1, label
    candidate = dict(bundle)
    candidate[key] = bundle[key].replace(orig,alt)
    compile(candidate[key],key,"exec")
    try:
        judge.check_source(candidate,*([(root/'workbench.py').read_text()] if s1 else []))
        print(label,'SURVIVED',flush=True)
    except Wrong as e:
        print(label,'REJECTED',str(e),flush=True)
