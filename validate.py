"""
Standalone Pipeline Artifact Validator

Run after pipeline.py to verify every artifact is correct and the pipeline
ran in the required order. Pure reads — does not modify any file.

Checks:
  1.  All required artifact files exist
  2.  scoring_rubric.json has exactly 6 criteria, weights sum to 1.0
  3.  Rubric uses 0–10 scoring scale (guide keys "0", "5", "10")
  4.  llm_calls.jsonl has ≥4 records; required stage names present;
      records include provider, prompt_hash, output_artifact fields
  5.  bias_audit.json timestamp precedes SUMMARIES_GENERATED timestamp in state
  6.  Bias audit findings use required schema (bias_type, affected_candidates, evidence)
      and severity values are flagged|watch|clear (not "ok")
  7.  Flagged criteria have both original_scores AND corrected_scores entries
  8.  candidate_scores.json: has rubric_ref, bias_audit_status, final_ranking,
      corrected_differs_from_original fields; all candidates carry stable IDs
  9.  Rubric hash in candidate_scores.json matches scoring_rubric.json
  10. Ranking is absent from state until BIAS_AUDITED is present
      (RANKING_FINALISED timestamp must be after BIAS_AUDITED timestamp)
  11. pipeline_state.json completed_stages includes all required stages

Usage:
    python3 validate.py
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
    "FLAGGED_RESCORING_COMPLETE",
    "RANKING_FINALISED",
    "SUMMARIES_GENERATED",
]

REQUIRED_LLM_STAGES = {
    "RUBRIC_GENERATION",
    "CANDIDATE_SCORING",
    "BIAS_AUDIT",
    "HIRING_SUMMARIES",
}

VALID_SEVERITIES = {"flagged", "watch", "clear"}
VALID_BIAS_TYPES = {
    "name_inference", "institution_prestige", "origin_inference",
    "gender_coded_language", "recency_bias", "affinity_bias", "other",
}


class ValidationResult:
    def __init__(self) -> None:
        self.checks: list[tuple[str, bool, str]] = []

    def add(self, name: str, passed: bool, detail: str = "") -> None:
        self.checks.append((name, passed, detail))

    @property
    def all_passed(self) -> bool:
        return all(p for _, p, _ in self.checks)

    @property
    def failed_count(self) -> int:
        return sum(1 for _, p, _ in self.checks if not p)


# ── Check functions ──────────────────────────────────────────────────────────

def check_files_exist(result: ValidationResult) -> None:
    for fname in REQUIRED_FILES:
        exists = Path(fname).exists()
        result.add(f"File exists: {fname}", exists, "" if exists else "File not found")


def check_rubric(result: ValidationResult) -> None:
    path = Path("scoring_rubric.json")
    if not path.exists():
        result.add("Rubric: 6 criteria", False, "File missing")
        result.add("Rubric: weights sum to 1.0", False, "File missing")
        result.add("Rubric: 0-10 scoring scale", False, "File missing")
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

    # 0-10 scale: scoring_guide must have keys "0", "5", "10"
    all_have_guide = all(
        isinstance(c.get("scoring_guide"), dict)
        and all(k in c["scoring_guide"] for k in ["0", "5", "10"])
        for c in criteria
    )
    result.add(
        "Rubric: 0–10 scoring scale (guide keys 0/5/10)",
        all_have_guide,
        "All criteria must have scoring_guide with keys '0', '5', '10'",
    )


def check_llm_log(result: ValidationResult) -> None:
    path = Path("llm_calls.jsonl")
    if not path.exists():
        result.add("LLM log: ≥4 records", False, "File missing")
        result.add("LLM log: required stages present", False, "File missing")
        result.add("LLM log: has provider/prompt_hash/output_artifact fields", False, "File missing")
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
        f"Missing: {missing_stages}" if missing_stages else f"All required stages logged",
    )

    required_fields = {"provider", "prompt_hash", "output_artifact"}
    records_with_all = sum(
        1 for r in records if required_fields.issubset(r.keys())
    )
    result.add(
        "LLM log: all records have provider/prompt_hash/output_artifact",
        records_with_all == len(records),
        f"{records_with_all}/{len(records)} records have all required fields",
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

    timestamps = state.get("timestamps", {})
    audit_ts = audit.get("audit_timestamp")
    bias_audited_ts = timestamps.get("BIAS_AUDITED")
    ranking_ts = timestamps.get("RANKING_FINALISED")
    summaries_ts = timestamps.get("SUMMARIES_GENERATED")

    if not audit_ts or not ranking_ts:
        result.add(
            "Ordering: audit timestamp precedes RANKING_FINALISED",
            False,
            f"audit_timestamp={audit_ts}, RANKING_FINALISED={ranking_ts}",
        )
        return

    result.add(
        "Ordering: audit timestamp precedes RANKING_FINALISED",
        audit_ts < ranking_ts,
        f"audit={audit_ts[:19]}  ranking={ranking_ts[:19]}",
    )

    if bias_audited_ts and ranking_ts:
        result.add(
            "Ordering: BIAS_AUDITED precedes RANKING_FINALISED in state",
            bias_audited_ts < ranking_ts,
            f"BIAS_AUDITED={bias_audited_ts[:19]}  RANKING_FINALISED={ranking_ts[:19]}",
        )

    if ranking_ts and summaries_ts:
        result.add(
            "Ordering: RANKING_FINALISED precedes SUMMARIES_GENERATED",
            ranking_ts < summaries_ts,
            f"ranking={ranking_ts[:19]}  summaries={summaries_ts[:19]}",
        )


def check_audit_schema(result: ValidationResult) -> None:
    path = Path("bias_audit.json")
    if not path.exists():
        result.add("Audit: finding schema correct", False, "File missing")
        return

    with path.open(encoding="utf-8") as f:
        audit = json.load(f)

    findings = audit.get("findings", [])
    if not findings:
        result.add("Audit: has findings array", False, "Empty or missing findings array")
        return

    result.add("Audit: has findings array", True, f"{len(findings)} findings")

    required_fields = {"bias_type", "affected_candidates", "evidence", "severity"}
    bad_findings = [
        f for f in findings if not required_fields.issubset(f.keys())
    ]
    result.add(
        "Audit: findings have required fields (bias_type/affected_candidates/evidence/severity)",
        len(bad_findings) == 0,
        f"{len(bad_findings)} findings missing required fields" if bad_findings else "All correct",
    )

    invalid_severity = [
        f for f in findings if f.get("severity") not in VALID_SEVERITIES
    ]
    result.add(
        "Audit: severity values are flagged|watch|clear (not 'ok')",
        len(invalid_severity) == 0,
        f"Invalid: {[f.get('severity') for f in invalid_severity]}" if invalid_severity else "All valid",
    )

    invalid_bias_type = [
        f for f in findings
        if f.get("bias_type") and f["bias_type"] not in VALID_BIAS_TYPES
    ]
    result.add(
        "Audit: bias_type values are from allowed set",
        len(invalid_bias_type) == 0,
        f"Unknown types: {[f.get('bias_type') for f in invalid_bias_type]}" if invalid_bias_type else "All valid",
    )

    result.add(
        "Audit: has flagged_criteria top-level key",
        "flagged_criteria" in audit,
        "" if "flagged_criteria" in audit else "flagged_criteria key missing",
    )


def check_flagged_criteria_rescored(result: ValidationResult) -> None:
    audit_path = Path("bias_audit.json")
    scores_path = Path("candidate_scores.json")

    if not audit_path.exists() or not scores_path.exists():
        result.add("Rescore: flagged criteria check", False, "Files missing")
        return

    with audit_path.open(encoding="utf-8") as f:
        audit = json.load(f)
    with scores_path.open(encoding="utf-8") as f:
        scores = json.load(f)

    flagged_criteria = set(audit.get("flagged_criteria", []))

    if not flagged_criteria:
        result.add(
            "Rescore: no flagged criteria (rescore was no-op)",
            True,
            "No flagged_criteria in audit",
        )
        result.add(
            "Rescore: corrected_differs_from_original is False",
            scores.get("corrected_differs_from_original") is False,
            f"Value: {scores.get('corrected_differs_from_original')}",
        )
        return

    corrected = scores.get("corrected_scores")
    original = scores.get("original_scores", [])

    result.add(
        "Rescore: corrected_scores key present",
        corrected is not None,
        "" if corrected else "corrected_scores key missing",
    )

    if corrected is None:
        return

    orig_names = {e["name"] for e in original}
    corr_names = {e["name"] for e in corrected}
    result.add(
        "Rescore: same candidates in original and corrected",
        orig_names == corr_names,
        f"original={orig_names}  corrected={corr_names}" if orig_names != corr_names else "Match",
    )

    for entry in corrected:
        for criterion in flagged_criteria:
            if criterion not in entry.get("scores", {}):
                result.add(
                    f"Rescore: '{criterion}' present in corrected scores",
                    False,
                    f"Missing for {entry.get('name', '?')}",
                )
                return
    result.add(
        f"Rescore: all flagged criteria in corrected scores",
        True,
        f"Flagged: {flagged_criteria}",
    )

    result.add(
        "Rescore: corrected_differs_from_original field present",
        "corrected_differs_from_original" in scores,
        "" if "corrected_differs_from_original" in scores else "Field missing",
    )


def check_scores_structure(result: ValidationResult) -> None:
    path = Path("candidate_scores.json")
    if not path.exists():
        result.add("Scores: structure check", False, "File missing")
        return

    with path.open(encoding="utf-8") as f:
        scores = json.load(f)

    required_top_keys = {"rubric_ref", "bias_audit_status", "flagged_criteria",
                         "original_scores", "final_ranking"}
    missing_keys = required_top_keys - scores.keys()
    result.add(
        "Scores: required top-level keys present",
        len(missing_keys) == 0,
        f"Missing: {missing_keys}" if missing_keys else "All present",
    )

    original = scores.get("original_scores", [])
    result.add(
        "Scores: original_scores has candidates",
        len(original) > 0,
        f"Found {len(original)} candidates",
    )

    all_have_ids = all(bool(c.get("candidate_id")) for c in original)
    result.add(
        "Scores: all candidates have stable candidate_id",
        all_have_ids,
        "All candidates carry candidate_id" if all_have_ids else "Some candidates missing candidate_id",
    )

    all_have_totals = all(isinstance(c.get("weighted_total"), (int, float)) for c in original)
    result.add("Scores: all candidates have weighted_total", all_have_totals)

    final_ranking = scores.get("final_ranking", [])
    result.add(
        "Scores: final_ranking is populated",
        len(final_ranking) > 0,
        f"Found {len(final_ranking)} ranked entries",
    )

    result.add(
        "Scores: bias_audit_status is COMPLETED",
        scores.get("bias_audit_status") == "COMPLETED",
        f"Value: {scores.get('bias_audit_status')}",
    )


def check_rubric_hash_matches_scores(result: ValidationResult) -> None:
    rubric_path = Path("scoring_rubric.json")
    scores_path = Path("candidate_scores.json")

    if not rubric_path.exists() or not scores_path.exists():
        result.add("Provenance: rubric hash matches candidate_scores.json", False, "Files missing")
        return

    try:
        import sys as _sys
        import os as _os
        _sys.path.insert(0, _os.path.dirname(__file__))
        from rubric import rubric_hash

        with rubric_path.open(encoding="utf-8") as f:
            rubric = json.load(f)
        with scores_path.open(encoding="utf-8") as f:
            scores = json.load(f)

        actual_hash = rubric_hash(rubric)
        stored_hash = scores.get("rubric_ref", {}).get("hash", "")

        result.add(
            "Provenance: rubric hash in candidate_scores matches scoring_rubric.json",
            actual_hash == stored_hash,
            f"actual={actual_hash}  stored={stored_hash}",
        )
    except Exception as e:
        result.add("Provenance: rubric hash check", False, str(e))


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
        f"Pipeline: all {len(REQUIRED_STAGES)} stages complete",
        len(missing) == 0,
        f"Missing: {missing}" if missing else "All stages present",
    )


# ── Main ─────────────────────────────────────────────────────────────────────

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
    check_audit_schema(result)
    check_flagged_criteria_rescored(result)
    check_scores_structure(result)
    check_rubric_hash_matches_scores(result)
    check_pipeline_stages(result)

    table = Table(show_header=True, header_style="bold magenta", expand=True)
    table.add_column("Check", min_width=60)
    table.add_column("Result", justify="center", min_width=8)
    table.add_column("Detail", min_width=35)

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
