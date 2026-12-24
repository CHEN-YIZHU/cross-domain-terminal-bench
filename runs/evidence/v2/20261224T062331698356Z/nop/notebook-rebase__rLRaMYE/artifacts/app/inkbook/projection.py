import workbench

def lookup(original, latest, fix):
    a, b = fix["write"]
    label = workbench.virtual(original, fix["view"]).encode()[a:b].decode()
    for key, item in latest["cells"].items():
        i = item["body"].find(label)
        if i >= 0:
            name, start = workbench.locate(latest, key, i)
            _, end = workbench.locate(latest, key, i+len(label))
            return dict(file=name, start=start, end=end, text=fix["text"])
