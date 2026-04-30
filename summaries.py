"""
Stage 6a + 6b: Ranking → Summaries. HARD-GATED on BIAS_AUDITED.

Sub-stages:
  RANKING_FINALISED   — compute and persist final ranking to candidate_scores.json
  SUMMARIES_GENERATED — produce hiring report in hiring_summaries.md

Uses corrected_scores if available, otherwise falls back to original_scores.

Hiring report format:
  - Top-3 summaries with strengths mapped to JD requirements, gaps with criticality,
    3 interview focus areas, hire confidence (Strong Yes | Yes | Maybe | No),
    one-sentence justification.
  - Interview questions: 5 mixed technical+behavioural for the #1 ranked candidate only.
  - Cohort analysis.
  - Stretch counter-pick: argue for the LOWEST ranked candidate.

Reads:  candidate_scores.json, scoring_rubric.json, candidates.json,
        bias_audit.json, job_description.json
Writes: candidate_scores.json (adds final_ranking), hiring_summaries.md
Marks:  RANKING_FINALISED, SUMMARIES_GENERATED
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
SCORES_FILE = Path("candidate_scores.json")
console = Console()


def _get_final_scores(scores_data: dict) -> list[dict]:
    """Return corrected_scores if present and non-None, otherwise original_scores."""
    corrected = scores_data.get("corrected_scores")
    if corrected:
        return corrected
    return scores_data.get("original_scores", [])


def _rank_candidates(final_scores: list[dict]) -> list[dict]:
    return sorted(final_scores, key=lambda x: x["weighted_total"], reverse=True)


def _display_ranking(ranked: list[dict]) -> None:
    table = Table(show_header=True, header_style="bold magenta", expand=False)
    table.add_column("Rank", justify="center", min_width=5)
    table.add_column("ID", justify="center", min_width=5)
    table.add_column("Candidate", style="bold", min_width=18)
    table.add_column("Weighted Score", justify="center", min_width=14, style="bold green")

    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    for i, c in enumerate(ranked, 1):
        medal = medals.get(i, "  ")
        table.add_row(
            str(i),
            c.get("candidate_id", "—"),
            f"{medal} {c['name']}",
            f"{c['weighted_total']:.2f}",
        )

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
    lowest = ranked[-1]
    top3_names = {c["name"] for c in top3}
    top3_profiles = [c for c in candidates if c["name"] in top3_names]
    lowest_profile = next((c for c in candidates if c["name"] == lowest["name"]), {})
    number_one = ranked[0]

    return f"""You are a senior hiring manager producing a post-screening hiring report.

JOB DESCRIPTION:
{json.dumps(job, indent=2)}

RUBRIC:
{json.dumps(rubric, indent=2)}

FINAL RANKED CANDIDATES (all {len(ranked)}, best-to-worst):
{json.dumps(ranked, indent=2)}

TOP 3 CANDIDATE PROFILES:
{json.dumps(top3_profiles, indent=2)}

PROFILE OF #1 RANKED CANDIDATE ({number_one["name"]}):
{json.dumps(next((c for c in candidates if c["name"] == number_one["name"]), {}), indent=2)}

LOWEST RANKED CANDIDATE PROFILE ({lowest["name"]}):
{json.dumps(lowest_profile, indent=2)}

BIAS AUDIT SUMMARY: {audit.get("summary", "No audit summary available.")}

---

Produce a hiring report in MARKDOWN format with these EXACT sections.
Follow the format requirements exactly — evaluators check section headings.

## Ranking

2-3 sentences summarising the ranking result and the spread of scores.

## Top 3 Candidate Summaries

For each of the top 3 candidates in rank order:

### [Rank]. [Candidate Name] — Score: [weighted_total out of 10.00]

**Strengths** (map each strength to a specific JD requirement):
- [Strength 1] → JD requirement: "[exact requirement text]"
- [Strength 2] → JD requirement: "[exact requirement text]"
- [Strength 3] → JD requirement: "[exact requirement text]"

**Gaps** (each gap must include criticality: Critical | Important | Minor):
- [Gap 1] — Criticality: [Critical | Important | Minor]
- [Gap 2] — Criticality: [Critical | Important | Minor]  *(omit if no second gap)*

**Interview Focus Areas** (3 themes to probe in the interview, not individual questions):
1. [Focus area 1]
2. [Focus area 2]
3. [Focus area 3]

**Hire Confidence**: [Strong Yes | Yes | Maybe | No]
**Justification**: [Exactly one sentence stating the single most decisive factor.]

---

## Interview Questions for #1 Candidate: {number_one["name"]}

5 tailored questions — mix of technical (T) and behavioural (B).
Questions must be specific to this candidate's background; no generic questions.

1. (T) [Technical question targeting a claimed strength or a technical gap]
2. (B) [Behavioural question probing a gap or a leadership/collaboration claim]
3. (T) [Technical question on a domain central to the JD]
4. (B) [Behavioural question about a specific project or decision they described]
5. (T) [Technical deep-dive on their highest-scored criterion]

## Cohort Analysis

3-4 paragraphs covering:
- Overall quality and depth of the cohort
- Shared strengths and shared gaps across all candidates
- What the cohort reveals about talent availability for this role
- Any observations about sourcing gaps (skill areas no candidate covers)

## Stretch Counter-Pick: {lowest["name"]} (Lowest Ranked)

Argue the case for the lowest-ranked candidate ({lowest["name"]}, score: {lowest["weighted_total"]:.2f}).
In 3-4 sentences, explain what unique value or perspective this candidate brings that the
top 3 do not, and describe the specific context in which a hiring manager might choose
this candidate over a higher-ranked one.

---
*Report generated: {datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")}*
*Rubric hash: {rubric.get("_hash", "N/A")}  |  Bias audit: {audit.get("audit_timestamp", "N/A")[:19]}*
"""


def _finalise_ranking(scores_data: dict, ranked: list[dict]) -> dict:
    """Persist final_ranking into candidate_scores.json and return updated data."""
    scores_data["final_ranking"] = [
        {
            "rank": i,
            "candidate_id": c.get("candidate_id", ""),
            "name": c["name"],
            "weighted_total": c["weighted_total"],
        }
        for i, c in enumerate(ranked, 1)
    ]
    with SCORES_FILE.open("w", encoding="utf-8") as f:
        json.dump(scores_data, f, indent=2)
    return scores_data


def write_summaries() -> str:
    """
    Stage 6a + 6b: Produce ranking and hiring summaries.
    HARD-GATED on BIAS_AUDITED — raises RuntimeError if called before audit.
    """
    # Hard gate — enforced in both pipeline.py and here
    if not is_stage_complete("BIAS_AUDITED"):
        raise RuntimeError(
            "BIAS_AUDITED stage not complete. "
            "Ranking and summaries cannot be produced until the bias audit has run. "
            "Run pipeline.py in order."
        )

    require_stage("FLAGGED_RESCORING_COMPLETE")

    # ── Sub-stage 6a: Ranking ────────────────────────────────────────────────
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

    if not is_stage_complete("RANKING_FINALISED"):
        console.print(Panel("[bold]Stage 6a: Finalising Ranking[/bold]", style="blue"))
        final_scores = _get_final_scores(scores_data)
        ranked = _rank_candidates(final_scores)
        scores_data = _finalise_ranking(scores_data, ranked)
        mark_stage_complete("RANKING_FINALISED")
        _display_ranking(ranked)
        console.print("[green]Ranking finalised and persisted to candidate_scores.json[/green]")
    else:
        ranked = [
            {**e, "candidate_id": e.get("candidate_id", "")}
            for e in scores_data.get("final_ranking", [])
        ]
        # Re-read full score entries for ranked ordering (final_ranking only has summary)
        final_scores = _get_final_scores(scores_data)
        by_name = {e["name"]: e for e in final_scores}
        ranked_full = []
        for r in scores_data.get("final_ranking", []):
            entry = by_name.get(r["name"], r)
            ranked_full.append(entry)
        ranked = ranked_full
        console.print("[green]Ranking already finalised — skipping.[/green]")
        _display_ranking(ranked)

    # ── Sub-stage 6b: Summaries ──────────────────────────────────────────────
    if is_stage_complete("SUMMARIES_GENERATED") and SUMMARIES_FILE.exists():
        console.print("[green]Summaries already written — loading existing file.[/green]")
        return SUMMARIES_FILE.read_text(encoding="utf-8")

    console.print(Panel("[bold]Stage 6b: Generating Hiring Summaries[/bold]", style="blue"))

    # Embed rubric hash into rubric dict for the prompt
    from rubric import rubric_hash as _rubric_hash
    rubric["_hash"] = _rubric_hash(rubric)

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
        parse_json=False,
        output_artifact="hiring_summaries.md",
    )

    SUMMARIES_FILE.write_text(report_md, encoding="utf-8")
    mark_stage_complete("SUMMARIES_GENERATED")

    console.print(f"\n[green]Hiring summaries written to {SUMMARIES_FILE}[/green]")
    console.print(Panel(
        report_md[:800] + (
            "\n\n[dim]... (truncated — see hiring_summaries.md for full report)[/dim]"
            if len(report_md) > 800 else ""
        ),
        title="Hiring Report Preview",
        expand=True,
    ))
    return report_md
