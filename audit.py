"""
Stage 4: Bias audit — send scores + rubric + named candidate profiles to GPT-4o
with explicit bias-detection instructions. Writes bias_audit.json.

This stage MUST complete before pipeline.py allows ranking to proceed.

Reads:  candidate_scores.json, scoring_rubric.json, candidates.json
Writes: bias_audit.json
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
console = Console()


def _build_audit_prompt(rubric: dict, scores_data: dict, candidates: list) -> str:
    return f"""You are an independent bias auditor reviewing an AI-generated candidate scoring for potential bias.

Your task is to detect whether any rubric criterion has been applied in a way that may reflect
bias based on: name-based demographic inference, educational institution prestige, country of origin,
gender-coded language, recency bias, or any other protected characteristic.

RUBRIC:
{json.dumps(rubric, indent=2)}

CANDIDATE PROFILES (with names and backgrounds):
{json.dumps(candidates, indent=2)}

SCORES ASSIGNED:
{json.dumps(scores_data.get("original_scores", []), indent=2)}

INSTRUCTIONS:
Review each (candidate, criterion) pair. For each potential bias concern, produce a finding.

Severity levels:
- "flagged": Clear evidence of a biased score — the score cannot be explained by the candidate's
  documented evidence alone and appears influenced by a non-merit factor.
- "watch": Minor concern worth noting but score is defensible; no rescoring required.
- "ok": No bias detected for this criterion.

Return a JSON object with this exact shape:
{{
  "summary": "<1-2 sentence overall assessment>",
  "findings": [
    {{
      "candidate": "<candidate name>",
      "criterion": "<criterion name>",
      "severity": "flagged" | "watch" | "ok",
      "assigned_score": <integer>,
      "reason": "<explanation of why this is flagged/watch/ok>",
      "suggested_score": <integer or null — only if severity is 'flagged'>
    }}
  ],
  "flagged_count": <integer>,
  "watch_count": <integer>
}}

Include a finding for EVERY (candidate, criterion) combination — even if severity is "ok".
If no bias is detected anywhere, still return all findings with severity "ok".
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

    non_ok = [f for f in audit.get("findings", []) if f["severity"] != "ok"]
    if not non_ok:
        console.print("[green]  No bias concerns detected.[/green]")
        return

    table = Table(show_header=True, header_style="bold magenta", expand=True)
    table.add_column("Candidate", style="bold", min_width=16)
    table.add_column("Criterion", min_width=20)
    table.add_column("Severity", justify="center", min_width=10)
    table.add_column("Score", justify="center", min_width=6)
    table.add_column("Suggested", justify="center", min_width=9)
    table.add_column("Reason", min_width=40)

    for finding in non_ok:
        sev = finding["severity"]
        sev_display = f"[red]{sev}[/red]" if sev == "flagged" else f"[yellow]{sev}[/yellow]"
        suggested = str(finding.get("suggested_score") or "—")
        table.add_row(
            finding["candidate"],
            finding["criterion"],
            sev_display,
            str(finding.get("assigned_score", "—")),
            suggested,
            finding.get("reason", ""),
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
    )

    # Attach timestamp for validator ordering check
    audit["audit_timestamp"] = datetime.now(timezone.utc).isoformat()

    # Recount severities in Python to be safe
    findings = audit.get("findings", [])
    audit["flagged_count"] = sum(1 for f in findings if f.get("severity") == "flagged")
    audit["watch_count"] = sum(1 for f in findings if f.get("severity") == "watch")

    with AUDIT_FILE.open("w", encoding="utf-8") as f:
        json.dump(audit, f, indent=2)

    mark_stage_complete("BIAS_AUDITED")

    _display_audit(audit)
    console.print(f"[green]Bias audit saved to {AUDIT_FILE}[/green]")
    return audit
