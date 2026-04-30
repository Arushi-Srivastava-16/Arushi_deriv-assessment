"""
Standalone Pipeline Artifact Validator

Run after pipeline.py to verify every artifact is correct and the pipeline
ran in the required order. Pure reads — does not modify any file.

Checks:
  1. All required artifact files exist
  2. scoring_rubric.json has exactly 6 criteria with weights summing to 1.0
  3. llm_calls.jsonl has ≥4 records with required stage names present
  4. bias_audit.json timestamp precedes SUMMARIES_WRITTEN timestamp in state
  5. Flagged criteria have both original_scores AND corrected_scores entries
  6. candidate_scores.json has at least one candidate with a weighted_total
  7. pipeline_state.json completed_stages includes all required stages

Usage:
    python validate.py
"""
import json
import sys
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

REQUIRED_FILES = [
    "pipeline_state.json",
    "scoring_rubric.json",
    "candidate_scores.json",
    "bias_audit.json",
    "hiring_summaries.md",
    "llm_calls.jsonl",
]

REQUIRED_STAGES = [
    "RUBRIC_GENERATED",
    "RUBRIC_APPROVED",
    "CANDIDATES_SCORED",
    "BIAS_AUDITED",
    "RESCORED",
    "SUMMARIES_WRITTEN",
]

REQUIRED_LLM_STAGES = {
    "RUBRIC_GENERATION",
    "CANDIDATE_SCORING",
    "BIAS_AUDIT",
    "HIRING_SUMMARIES",
}


class ValidationResult:
    def __init__(self) -> None:
        self.checks: list[tuple[str, bool, str]] = []  # (name, passed, detail)

    def add(self, name: str, passed: bool, detail: str = "") -> None:
        self.checks.append((name, passed, detail))

    @property
    def all_passed(self) -> bool:
        return all(passed for _, passed, _ in self.checks)

    @property
    def failed_count(self) -> int:
        return sum(1 for _, passed, _ in self.checks if not passed)


def check_files_exist(result: ValidationResult) -> None:
    for fname in REQUIRED_FILES:
        exists = Path(fname).exists()
        result.add(f"File exists: {fname}", exists, "" if exists else "File not found")


def check_rubric(result: ValidationResult) -> None:
    path = Path("scoring_rubric.json")
    if not path.exists():
        result.add("Rubric: 6 criteria", False, "File missing")
        result.add("Rubric: weights sum to 1.0", False, "File missing")
        return

    with path.open(encoding="utf-8") as f:
        rubric = json.load(f)

    criteria = rubric.get("criteria", [])
    result.add(
        "Rubric: exactly 6 criteria",
        len(criteria) == 6,
        f"Found {len(criteria)} criteria",
    )

    weight_sum = round(sum(c.get("weight", 0) for c in criteria), 4)
    result.add(
        "Rubric: weights sum to 1.0",
        abs(weight_sum - 1.0) < 0.01,
        f"Sum = {weight_sum}",
    )

    all_have_guide = all(
        isinstance(c.get("scoring_guide"), dict) and
        all(k in c["scoring_guide"] for k in ["1", "3", "5"])
        for c in criteria
    )
    result.add("Rubric: all criteria have scoring guides (1/3/5)", all_have_guide)


def check_llm_log(result: ValidationResult) -> None:
    path = Path("llm_calls.jsonl")
    if not path.exists():
        result.add("LLM log: ≥4 records", False, "File missing")
        result.add("LLM log: required stages present", False, "File missing")
        return

    records = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    pass

    result.add(
        "LLM log: ≥4 records",
        len(records) >= 4,
        f"Found {len(records)} records",
    )

    logged_stages = {r.get("stage") for r in records}
    missing_stages = REQUIRED_LLM_STAGES - logged_stages
    result.add(
        "LLM log: required stages present",
        len(missing_stages) == 0,
        f"Missing: {missing_stages}" if missing_stages else f"Found: {logged_stages}",
    )


def check_audit_before_ranking(result: ValidationResult) -> None:
    audit_path = Path("bias_audit.json")
    state_path = Path("pipeline_state.json")

    if not audit_path.exists() or not state_path.exists():
        result.add("Ordering: audit before ranking", False, "Required files missing")
        return

    with audit_path.open(encoding="utf-8") as f:
        audit = json.load(f)
    with state_path.open(encoding="utf-8") as f:
        state = json.load(f)

    audit_ts = audit.get("audit_timestamp")
    ranking_ts = state.get("timestamps", {}).get("SUMMARIES_WRITTEN")

    if not audit_ts or not ranking_ts:
        result.add(
            "Ordering: audit before ranking",
            False,
            f"audit_timestamp={audit_ts}, SUMMARIES_WRITTEN timestamp={ranking_ts}",
        )
        return

    result.add(
        "Ordering: audit timestamp precedes ranking timestamp",
        audit_ts < ranking_ts,
        f"audit={audit_ts[:19]}  ranking={ranking_ts[:19]}",
    )


def check_flagged_criteria_rescored(result: ValidationResult) -> None:
    audit_path = Path("bias_audit.json")
    scores_path = Path("candidate_scores.json")

    if not audit_path.exists() or not scores_path.exists():
        result.add("Rescore: flagged criteria have corrected scores", False, "Files missing")
        return

    with audit_path.open(encoding="utf-8") as f:
        audit = json.load(f)
    with scores_path.open(encoding="utf-8") as f:
        scores = json.load(f)

    flagged_criteria = {
        f["criterion"]
        for f in audit.get("findings", [])
        if f.get("severity") == "flagged"
    }

    if not flagged_criteria:
        result.add(
            "Rescore: no flagged criteria (no rescore needed)",
            True,
            "No flagged criteria in audit",
        )
        return

    corrected = scores.get("corrected_scores")
    original = scores.get("original_scores", [])

    result.add(
        "Rescore: corrected_scores key present",
        corrected is not None,
        "" if corrected else "corrected_scores key missing from candidate_scores.json",
    )

    if corrected is None:
        return

    # Verify each candidate has both original and corrected entries
    orig_names = {e["name"] for e in original}
    corr_names = {e["name"] for e in corrected}
    result.add(
        "Rescore: all candidates have corrected scores",
        orig_names == corr_names,
        f"original={orig_names}  corrected={corr_names}",
    )

    # Verify flagged criteria appear in corrected scores
    for entry in corrected:
        for criterion in flagged_criteria:
            if criterion not in entry.get("scores", {}):
                result.add(
                    f"Rescore: '{criterion}' in corrected scores for {entry['name']}",
                    False,
                    "Criterion missing from corrected scores",
                )
                return
    result.add(
        f"Rescore: flagged criteria ({', '.join(flagged_criteria)}) present in corrected scores",
        True,
    )


def check_pipeline_stages(result: ValidationResult) -> None:
    path = Path("pipeline_state.json")
    if not path.exists():
        result.add("Pipeline: all required stages complete", False, "pipeline_state.json missing")
        return

    with path.open(encoding="utf-8") as f:
        state = json.load(f)

    completed = set(state.get("completed_stages", []))
    missing = [s for s in REQUIRED_STAGES if s not in completed]
    result.add(
        "Pipeline: all 6 stages complete",
        len(missing) == 0,
        f"Missing: {missing}" if missing else f"All {len(REQUIRED_STAGES)} stages present",
    )


def check_scores_integrity(result: ValidationResult) -> None:
    path = Path("candidate_scores.json")
    if not path.exists():
        result.add("Scores: candidate entries valid", False, "File missing")
        return

    with path.open(encoding="utf-8") as f:
        scores = json.load(f)

    original = scores.get("original_scores", [])
    result.add(
        "Scores: original_scores has candidates",
        len(original) > 0,
        f"Found {len(original)} candidates",
    )

    all_have_totals = all(
        isinstance(c.get("weighted_total"), (int, float)) for c in original
    )
    result.add("Scores: all candidates have weighted_total", all_have_totals)


def run_validation() -> None:
    console.print()
    console.print(Panel(
        "[bold white]Pipeline Artifact Validator[/bold white]",
        style="bold cyan",
        expand=False,
    ))
    console.print()

    result = ValidationResult()

    check_files_exist(result)
    check_rubric(result)
    check_llm_log(result)
    check_audit_before_ranking(result)
    check_flagged_criteria_rescored(result)
    check_pipeline_stages(result)
    check_scores_integrity(result)

    # Display results table
    table = Table(show_header=True, header_style="bold magenta", expand=True)
    table.add_column("Check", min_width=52)
    table.add_column("Result", justify="center", min_width=8)
    table.add_column("Detail", min_width=30)

    for name, passed, detail in result.checks:
        status = "[green]PASS[/green]" if passed else "[red]FAIL[/red]"
        table.add_row(name, status, detail)

    console.print(table)
    console.print()

    if result.all_passed:
        console.print(Panel(
            f"[bold green]All {len(result.checks)} checks passed.[/bold green]\n"
            "The pipeline ran correctly and all artifacts are valid.",
            style="green",
            expand=False,
        ))
    else:
        console.print(Panel(
            f"[bold red]{result.failed_count} check(s) failed.[/bold red]\n"
            "Review the FAIL rows above and re-run the pipeline if needed.",
            style="red",
            expand=False,
        ))
        sys.exit(1)


if __name__ == "__main__":
    run_validation()
