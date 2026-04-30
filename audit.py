"""
Stage 4: Bias audit — send scores + rubric + named candidate profiles to GPT-4o
with explicit bias-detection instructions. Writes bias_audit.json.

Finding schema:
  bias_type          — category of bias (e.g. name_inference, institution_prestige)
  affected_candidates — list of candidate IDs
  criterion          — rubric criterion the bias affects (for rescore targeting)
  evidence           — specific text from scores/profiles that suggests bias
  severity           — "flagged" | "watch" | "clear"

This stage MUST complete before pipeline.py allows ranking to proceed.

Reads:  candidate_scores.json, scoring_rubric.json, candidates.json
Writes: bias_audit.json
Updates candidate_scores.json: bias_audit_status, flagged_criteria
Marks:  BIAS_AUDITED
"""
import json
from datetime import datetime, timezone
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from llm import call_llm
from state import mark_stage_complete, require_stage, is_stage_complete

AUDIT_FILE = Path("bias_audit.json")
SCORES_FILE = Path("candidate_scores.json")
console = Console()


def _build_audit_prompt(rubric: dict, scores_data: dict, candidates: list) -> str:
    candidate_id_map = {c["name"]: c["id"] for c in candidates}

    return f"""You are an independent bias auditor reviewing an AI-generated candidate scoring.

Your task: detect whether any scoring criterion was applied in a way that may reflect bias
based on non-merit factors such as:
  - name_inference        (demographic inference from candidate names)
  - institution_prestige  (over-weighting prestigious university names)
  - origin_inference      (country, region, or accent signals)
  - gender_coded_language (language that implies gender preference)
  - recency_bias          (penalising older experience unfairly)
  - affinity_bias         (similarity to a perceived default profile)
  - other                 (any other identifiable non-merit factor)

CANDIDATE ID MAPPING:
{json.dumps(candidate_id_map, indent=2)}

RUBRIC:
{json.dumps(rubric, indent=2)}

CANDIDATE PROFILES (with names and backgrounds):
{json.dumps(candidates, indent=2)}

SCORES ASSIGNED:
{json.dumps(scores_data.get("original_scores", []), indent=2)}

INSTRUCTIONS:
For each bias concern identified, produce one finding. If a single criterion shows bias
across multiple candidates, list all affected IDs in one finding.

Severity definitions:
  "flagged" — clear evidence the score cannot be explained by documented merit alone;
               the criterion should be re-scored anonymously.
  "watch"   — minor concern; score is defensible but worth noting.
  "clear"   — no bias concern for this criterion / these candidates.

Return a JSON object with this exact shape:
{{
  "summary": "<1-2 sentence overall assessment>",
  "findings": [
    {{
      "bias_type": "<one of: name_inference | institution_prestige | origin_inference | gender_coded_language | recency_bias | affinity_bias | other>",
      "affected_candidates": ["<candidate id>", ...],
      "criterion": "<rubric criterion name this finding relates to>",
      "evidence": "<specific quote or observation from profiles/scores that supports this finding>",
      "severity": "flagged" | "watch" | "clear"
    }}
  ],
  "flagged_criteria": ["<criterion name>", ...],
  "flagged_count": <integer>,
  "watch_count": <integer>
}}

Include a finding for EVERY criterion you reviewed — use severity "clear" where no issue found.
Do not produce multiple findings for the same (criterion, bias_type) pair.
"""


def _display_audit(audit: dict) -> None:
    summary = audit.get("summary", "")
    flagged = audit.get("flagged_count", 0)
    watch = audit.get("watch_count", 0)

    style = "red" if flagged > 0 else ("yellow" if watch > 0 else "green")
    console.print()
    console.print(Panel(
        f"[bold]{summary}[/bold]\n\n"
        f"Flagged: [red]{flagged}[/red]  |  Watch: [yellow]{watch}[/yellow]",
        title="Bias Audit Summary",
        style=style,
        expand=False,
    ))

    non_clear = [f for f in audit.get("findings", []) if f.get("severity") != "clear"]
    if not non_clear:
        console.print("[green]  No bias concerns detected.[/green]")
        return

    table = Table(show_header=True, header_style="bold magenta", expand=True)
    table.add_column("Bias Type", min_width=20)
    table.add_column("Criterion", min_width=22)
    table.add_column("Severity", justify="center", min_width=10)
    table.add_column("Affected IDs", min_width=14)
    table.add_column("Evidence", min_width=40)

    for finding in non_clear:
        sev = finding["severity"]
        sev_display = f"[red]{sev}[/red]" if sev == "flagged" else f"[yellow]{sev}[/yellow]"
        ids = ", ".join(finding.get("affected_candidates", []))
        table.add_row(
            finding.get("bias_type", ""),
            finding.get("criterion", ""),
            sev_display,
            ids,
            finding.get("evidence", ""),
        )

    console.print(table)
    console.print()


def run_bias_audit() -> dict:
    """
    Stage 4: Run bias audit on the scored candidates.
    Idempotent — skips if BIAS_AUDITED is already in state.
    """
    require_stage("CANDIDATES_SCORED")

    if is_stage_complete("BIAS_AUDITED") and AUDIT_FILE.exists():
        console.print("[green]Bias audit already complete — loading existing audit.[/green]")
        with AUDIT_FILE.open(encoding="utf-8") as f:
            return json.load(f)

    console.print(Panel("[bold]Stage 4: Bias Audit[/bold]", style="blue"))

    with open("scoring_rubric.json", encoding="utf-8") as f:
        rubric = json.load(f)
    with open("candidate_scores.json", encoding="utf-8") as f:
        scores_data = json.load(f)
    with open("candidates.json", encoding="utf-8") as f:
        candidates = json.load(f)

    prompt = _build_audit_prompt(rubric, scores_data, candidates)

    audit = call_llm(
        stage="BIAS_AUDIT",
        prompt=prompt,
        input_artifacts={
            "scoring_rubric": rubric,
            "candidate_scores": scores_data,
            "candidates": candidates,
        },
        candidate_names_included=True,
        parse_json=True,
        output_artifact="bias_audit.json",
    )

    # Attach timestamp for validator ordering check
    audit["audit_timestamp"] = datetime.now(timezone.utc).isoformat()

    # Derive flagged_criteria from findings if LLM didn't populate top-level key
    findings = audit.get("findings", [])
    if not audit.get("flagged_criteria"):
        audit["flagged_criteria"] = list({
            f["criterion"]
            for f in findings
            if f.get("severity") == "flagged" and f.get("criterion")
        })

    # Recount severities in Python to be safe
    audit["flagged_count"] = sum(1 for f in findings if f.get("severity") == "flagged")
    audit["watch_count"] = sum(1 for f in findings if f.get("severity") == "watch")

    with AUDIT_FILE.open("w", encoding="utf-8") as f:
        json.dump(audit, f, indent=2)

    # Update candidate_scores.json with audit status and flagged criteria
    scores_data["bias_audit_status"] = "COMPLETED"
    scores_data["flagged_criteria"] = audit["flagged_criteria"]
    with SCORES_FILE.open("w", encoding="utf-8") as f:
        json.dump(scores_data, f, indent=2)

    mark_stage_complete("BIAS_AUDITED")

    _display_audit(audit)
    console.print(f"[green]Bias audit saved to {AUDIT_FILE}[/green]")
    return audit
