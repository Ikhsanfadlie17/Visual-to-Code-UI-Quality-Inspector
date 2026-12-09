import re
import uuid
from pathlib import Path

from app.schemas import RunResult

_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SAFE_FILENAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class RunStore:
    def __init__(self, base_dir: Path):
        self.base_dir = base_dir.resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _run_dir(self, run_id: str) -> Path:
        if not _SAFE_ID.match(run_id):
            raise ValueError(f"Invalid run_id: {run_id!r}")
        target = (self.base_dir / run_id).resolve()
        if not target.is_relative_to(self.base_dir):
            raise ValueError("Invalid run_id path")
        return target

    def create_run_dir(self) -> tuple[str, Path]:
        run_id = uuid.uuid4().hex[:12]
        run_dir = self._run_dir(run_id)
        run_dir.mkdir(parents=True, exist_ok=True)
        return run_id, run_dir

    def resolve_artifact(self, run_id: str, filename: str) -> Path:
        if not _SAFE_FILENAME.match(filename) or ".." in filename:
            raise ValueError(f"Invalid artifact filename: {filename!r}")
        run_dir = self._run_dir(run_id)
        target = (run_dir / filename).resolve()
        if not target.is_relative_to(run_dir):
            raise ValueError("Path traversal rejected")
        return target

    def save_bytes(self, run_id: str, filename: str, data: bytes) -> Path:
        path = self.resolve_artifact(run_id, filename)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def save_text(self, run_id: str, filename: str, content: str) -> Path:
        path = self.resolve_artifact(run_id, filename)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def save_run(self, run: RunResult) -> Path:
        return self.save_text(run.run_id, "run.json", run.model_dump_json(indent=2))

    def load_run(self, run_id: str) -> RunResult:
        path = self.resolve_artifact(run_id, "run.json")
        if not path.exists():
            raise FileNotFoundError(f"Run {run_id} not found")
        return RunResult.model_validate_json(path.read_text(encoding="utf-8"))
