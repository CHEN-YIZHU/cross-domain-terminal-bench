import workbench

def snapshot(batch):
    return workbench.replay(batch["base"], batch["events"])
