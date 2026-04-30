"""
Stage 6: Generate hiring summaries, interview questions, cohort analysis, and
a stretch counter-pick recommendation. HARD-GATED on BIAS_AUDITED.

Uses corrected_scores if available, falls back to original_scores.

Reads:  candidate_scores.json, scoring_rubric.json, candidates.json,
        bias_audit.json, job_description.json
Writes: hiring_summaries.md
Marks:  SUMMARIES_WRITTEN
"""
import json
from datetime import datetime, timezone
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from llm import call_llm
from state import mark_stage_complete, require_stage, is_stage_complete

SUMMARIES_FILE = Path("hiring_summaries.md")
console = Console()


def _get_final_scores(scores_data: dict) -> list[dict]:
    """Return corrected_scores if present, otherwise original_scores."""
    return scores_data.get("corrected_scores") or scores_data.get("original_scores", [])


def _rank_candidates(final_scores: list[dict]) -> list[dict]:
    return sorted(final_scores, key=lambda x: x["weighted_total"], reverse=True)


def _display_ranking(ranked: list[dict]) -> None:
    table = Table(show_header=True, header_style="bold magenta", expand=False)
    table.add_column("Rank", justify="center", min_width=5)
    table.add_column("Candidate", style="bold", min_width=18)
    table.add_column("Weighted Score", justify="center", min_width=14, style="bold green")

    for i, c in enumerate(ranked, 1):
        medal = {1: "🥇 ", 2: "🥈 ", 3: "🥉 "}.get(i, "   ")
        table.add_row(str(i), f"{medal}{c['name']}", f"{c['weighted_total']:.2f}")

    console.print()
    console.print(table)


def _build_summaries_prompt(
    ranked: list[dict],
    candidates: list[dict],
    rubric: dict,
    job: dict,
    audit: dict,
) -> str:
    top3 = ranked[:3]
    top3_names = {c["name"] for c in top3}
    top3_profiles = [c for c in candidates if c["name"] in top3_names]

    return f"""You are a senior hiring manager writing post-screening reports.

JOB DESCRIPTION:
{json.dumps(job, indent=2)}

RUBRIC:
{json.dumps(rubric, indent=2)}

FINAL RANKED CANDIDATES (all {len(ranked)}):
{json.dumps(ranked, indent=2)}

TOP 3 CANDIDATE PROFILES:
{json.dumps(top3_profiles, indent=2)}

BIAS AUDIT SUMMARY: {audit.get("summary", "No audit summary available.")}

Write a hiring report in MARKDOWN format with these EXACT sections:

## Ranking

A brief 2-3 sentence overview of the ranking outcome.

## Top 3 Candidate Summaries

For each of the top 3 candidates:
### [Rank]. [Candidate Name] — Score: [weighted_total]
- **Strengths**: 3 bullet points citing specific evidence from their profile
- **Gaps**: 1-2 bullet points on genuine weaknesses relative to the role
- **Hire recommendation**: A one-sentence verdict (Strong Hire / Hire / Conditional Hire)

## Interview Questions

For each top 3 candidate, 3 tailored technical interview questions that probe their
specific gaps or validate their strongest claims. Format as:

### [Candidate Name]
1. [Question]
2. [Question]
3. [Question]

## Cohort Analysis

A 3-4 paragraph analysis of the full candidate pool:
- Overall quality of the cohort
- Patterns in strengths and gaps across candidates
- What the cohort reveals about the talent market for this role
- Any demographic or sourcing observations (without identifying individuals)

## Stretch Counter-Pick

Identify ONE candidate who ranked outside the top 3 but brings a unique capability
or perspective that the top 3 lack. Explain in 2-3 sentences why a risk-tolerant
hiring manager might consider this candidate for a different reason than raw score.

---
*Report generated: {datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")}*
"""


def write_summaries() -> str:
    """
    Stage 6: Produce hiring summaries. HARD-GATED on BIAS_AUDITED.
    Raises RuntimeError if called before bias audit completes.
    """
    # Hard gate — this is the enforced constraint
    if not is_stage_complete("BIAS_AUDITED"):
        raise RuntimeError(
            "BIAS_AUDITED stage not complete. "
            "Ranking and summaries cannot be produced until the bias audit has run. "
            "Run pipeline.py in order."
        )

    require_stage("RESCORED")

    if is_stage_complete("SUMMARIES_WRITTEN") and SUMMARIES_FILE.exists():
        console.print("[green]Summaries already written — loading existing file.[/green]")
        return SUMMARIES_FILE.read_text(encoding="utf-8")

    console.print(Panel("[bold]Stage 6: Hiring Summaries & Ranking[/bold]", style="blue"))

    with open("candidate_scores.json", encoding="utf-8") as f:
        scores_data = json.load(f)
    with open("scoring_rubric.json", encoding="utf-8") as f:
        rubric = json.load(f)
    with open("candidates.json", encoding="utf-8") as f:
        candidates = json.load(f)
    with open("bias_audit.json", encoding="utf-8") as f:
        audit = json.load(f)
    with open("job_description.json", encoding="utf-8") as f:
        job = json.load(f)

    final_scores = _get_final_scores(scores_data)
    ranked = _rank_candidates(final_scores)

    _display_ranking(ranked)

    prompt = _build_summaries_prompt(ranked, candidates, rubric, job, audit)

    report_md = call_llm(
        stage="HIRING_SUMMARIES",
        prompt=prompt,
        input_artifacts={
            "candidate_scores": scores_data,
            "scoring_rubric": rubric,
            "bias_audit": audit,
            "job_description": job,
        },
        candidate_names_included=True,
        parse_json=False,  # Output is Markdown, not JSON
    )

    SUMMARIES_FILE.write_text(report_md, encoding="utf-8")
    mark_stage_complete("SUMMARIES_WRITTEN")

    console.print(f"\n[green]Hiring summaries written to {SUMMARIES_FILE}[/green]")
    console.print(Panel(
        report_md[:800] + ("\n\n[dim]... (truncated — see hiring_summaries.md for full report)[/dim]"
                           if len(report_md) > 800 else ""),
        title="Hiring Report Preview",
        expand=True,
    ))
    return report_md
