def submit(version, edits):
    if not edits:
        return dict(kind="reject",version=version)
    return dict(kind="submit", edits=edits, version=version)
