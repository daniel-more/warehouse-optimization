"""Runtime configuration. Secrets and writable paths are external to the image."""
import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(
        os.getenv("WAREHOUSE_DATA_DIR", "app_data")))
    reference_dir: Path = field(default_factory=lambda: Path(
        os.getenv("WAREHOUSE_REFERENCE_DIR", "results")))
    api_key: str = field(
        default_factory=lambda: os.getenv("WAREHOUSE_API_KEY", ""))
    max_active: int = field(
        default_factory=lambda: int(os.getenv("WAREHOUSE_MAX_ACTIVE", "8")))
    max_history: int = field(
        default_factory=lambda: int(os.getenv("WAREHOUSE_MAX_HISTORY", "200")))
    job_timeout: float = field(default_factory=lambda: float(
        os.getenv("WAREHOUSE_JOB_TIMEOUT", "1800")))
    poll_seconds: float = field(default_factory=lambda: float(
        os.getenv("WAREHOUSE_POLL_SECONDS", "0.5")))

    def __post_init__(self):
        object.__setattr__(self, "data_dir", Path(self.data_dir).resolve())
        object.__setattr__(self, "reference_dir",
                           Path(self.reference_dir).resolve())
        if not 1 <= self.max_active <= self.max_history or self.job_timeout <= 0 or self.poll_seconds <= 0:
            raise ValueError("Invalid queue or timeout settings")

    @property
    def database(self):
        return self.data_dir / "jobs.sqlite3"

    @property
    def runs(self):
        return self.data_dir / "runs"

    @property
    def lock(self):
        return self.data_dir / "worker.lock"
