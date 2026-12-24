version=0
def handle(message):
    global version
    version=len(message["events"]) if message["kind"]=="start" else version+len(message["events"])
    return {"kind":"reject","version":version}
