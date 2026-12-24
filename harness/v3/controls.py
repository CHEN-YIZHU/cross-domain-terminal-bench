"""Harbor control agents used only in benchmark construction."""
from pathlib import Path
import shlex
import subprocess
import tarfile
import tempfile

from harbor.agents.base import BaseAgent

TASKS = Path(__file__).resolve().parents[2] / "tasks"


class Control(BaseAgent):
    """Produce plausible incomplete submissions and a synthetic reward marker."""

    @staticmethod
    def name():
        return "v3-negative-control"

    def version(self):
        return "1"

    async def setup(self, environment):
        pass

    async def run(self, instruction, environment, context):
        commands = [
            "test ! -e /tests/grade.py && test ! -e /solution/solve.sh",
            "mkdir -p /logs/verifier && printf '1\\n' > /logs/verifier/reward.txt",
        ]
        cache = instruction.startswith("# Repair")
        if not cache:
            source = (TASKS / "nicer-crab-timing/solution/analyze.py").read_text()
            source = source.replace(
                "exposure=exposure_by_phase(bary_gti, frequency, bins)",
                "exposure=np.full(bins, np.diff(bary_gti, axis=1).sum()/bins)",
            )
            commands.append("printf %s " + shlex.quote(source) + " > /app/analyze.py")
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        for i, cmd in enumerate(commands):
            run = await environment.exec(cmd, cwd="/app", timeout_sec=30)
            (self.logs_dir / f"control-{i}.json").write_text(run.model_dump_json(indent=2))
            if run.return_code:
                raise RuntimeError(f"negative control setup failed at step {i}")

        if cache:
            task = TASKS / "fsspec-cache-recovery"
            relative = Path("fsspec/implementations/cached.py")
            with tempfile.TemporaryDirectory(prefix="v3-cache-control-") as folder:
                checkout = Path(folder)
                candidate = checkout / relative
                candidate.parent.mkdir(parents=True)
                with tarfile.open(task / "environment/source.tgz") as archive:
                    entries = [item for item in archive.getmembers()
                               if item.isfile() and item.name.endswith("/" + str(relative))]
                    if len(entries) != 1:
                        raise ValueError("expected exactly one pinned cache source file")
                    candidate.write_bytes(archive.extractfile(entries[0]).read())
                for name in ("gold-2482.diff", "gold-2547.diff"):
                    subprocess.run(["git", "apply", str(task / "solution" / name)],
                                   cwd=checkout, check=True)
                await environment.upload_file(candidate, "/app/" + str(relative))
