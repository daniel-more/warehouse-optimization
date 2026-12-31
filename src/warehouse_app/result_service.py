"""Read only terminal successful outputs; expose no arbitrary filesystem paths."""
import json
import re
from pathlib import Path

import pandas as pd

NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,100}\.(?:csv|json|log)\Z")
REQUIRED = ("comparison.csv", "solver_diagnostics.csv", "run_manifest.json")


def result_dir(settings, id):
    return settings.runs / id / "results"


def allowed_file(directory: Path, filename: str):
    if not NAME.fullmatch(filename) or filename not in available_files(
            directory):
        raise FileNotFoundError(filename)
    path = directory / filename
    if path.is_symlink() or not path.is_file() or path.resolve(
    ).parent != directory.resolve():
        raise FileNotFoundError(filename)
    return path


def available_files(directory):
    return sorted(
        p.name for p in directory.iterdir()
        if p.is_file() and not p.is_symlink() and NAME.fullmatch(p.name))


def records(path):
    return json.loads(pd.read_csv(path).to_json(orient="records"))


def verify_outputs(directory, config):
    for f in REQUIRED:
        allowed_file(directory, f)
    manifest = json.loads((directory / "run_manifest.json").read_text())
    expected = dict(config)
    if expected.get("mode") == "independent": expected.pop("mode")
    actual_cfg = manifest.get("config") or {}
    if expected.get("mode") == "strategy_study":
        if any(actual_cfg.get(k) != v for k, v in expected.items()):
            raise ValueError("Output manifest configuration mismatch")
        allowed_file(directory, "sensitivity.csv")
    elif actual_cfg != expected:
        raise ValueError("Output manifest configuration mismatch")
    rows = records(directory / "comparison.csv")
    if not rows or any(
            not {"method", "objective", "fill_rate", "unmet"} <= r.keys()
            for r in rows):
        raise ValueError("Invalid output comparison table")
    records(directory / "solver_diagnostics.csv")
    return rows
