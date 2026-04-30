"""
Shared helpers for reading and writing pipeline_state.json.
Every stage module imports from here — state is never managed inline.
"""
import json
from datetime import datetime, timezone
from pathlib import Path

STATE_FILE = Path("pipeline_state.json")

_EMPTY_STATE: dict = {"completed_stages": [], "timestamps": {}}


def read_state() -> dict:
    if not STATE_FILE.exists():
        return {"completed_stages": [], "timestamps": {}}
    with STATE_FILE.open(encoding="utf-8") as f:
        return json.load(f)


def write_state(state: dict) -> None:
    with STATE_FILE.open("w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def mark_stage_complete(stage: str) -> None:
    state = read_state()
    if stage not in state["completed_stages"]:
        state["completed_stages"].append(stage)
    state["timestamps"][stage] = datetime.now(timezone.utc).isoformat()
    write_state(state)


def is_stage_complete(stage: str) -> bool:
    return stage in read_state()["completed_stages"]


def require_stage(stage: str) -> None:
    """Raise RuntimeError if the given stage has not been completed yet."""
    if not is_stage_complete(stage):
        raise RuntimeError(
            f"Stage '{stage}' has not been completed. "
            "Run pipeline.py in order — do not skip stages."
        )


def reset_state() -> None:
    """Wipe pipeline state. Used to restart the pipeline from scratch."""
    write_state({"completed_stages": [], "timestamps": {}})
