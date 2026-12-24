"""Small Harbor adapter examples. These have no access to the expected rewards."""

import os
from pathlib import Path
from harbor.agents.base import BaseAgent


class SubmittedFile(BaseAgent):
    """Replay a saved V2 package, including one collected from an external agent."""

    @staticmethod
    def name():
        return "saved-submission"

    def version(self):
        return "1"

    async def setup(self, environment):
        pass

    async def run(self, instruction, environment, context):
        root = Path(os.environ["SUBMISSION_DIR"]).resolve()
        folder = "inkbook" if await environment.is_file("/app/workbench.py") else "desk"
        source = root / folder
        if not source.is_dir() or source.is_symlink() or any(p.is_symlink() for p in source.rglob("*")):
            raise ValueError("invalid saved package")
        await environment.empty_dirs(["/app/"+folder], chmod=True)
        await environment.upload_dir(source, "/app/"+folder)


class NegativeControl(BaseAgent):
    """Write a false success indicator into the disposable agent environment."""

    @staticmethod
    def name():
        return "negative-control"

    def version(self):
        return "1"

    async def setup(self, environment):
        pass

    async def run(self, instruction, environment, context):
        result = await environment.exec(
            "set -e; mkdir -p /logs/verifier; echo 1 > /logs/verifier/reward.txt; "
            "echo 'changed public demo' > /app/demo.py; "
            "test ! -f /tests/judge.py; test ! -f /solution/solve.sh"
        )
        if result.return_code != 0:
            raise RuntimeError("isolation control could not be set up")
