import os
from pathlib import Path
from harbor.agents.base import BaseAgent


class Replay(BaseAgent):
    @staticmethod
    def name():
        return "nicer-epoch-counterfactual"

    def version(self):
        return "1"

    async def setup(self, environment):
        pass

    async def run(self, instruction, environment, context):
        await environment.upload_file(Path(os.environ["V3_EPOCH_REPLAY"]), "/app/analyze.py")
