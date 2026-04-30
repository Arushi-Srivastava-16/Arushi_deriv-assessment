"""
Stage 3: Score all candidates against the approved rubric in a single batch LLM call.

Scoring scale: 0–10 integers.
Each candidate entry carries their stable id for downstream traceability.

Reads:  scoring_rubric.json, candidates.json
Writes: candidate_scores.json  (key: original_scores, plus rubric_ref metadata)
Marks:  CANDIDATES_SCORED
"""
import json
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from llm import call_llm
from rubric import rubric_hash
from state import mark_stage_complete, require_stage, is_stage_complete

SCORES_FILE = Path("candidate_scores.json")
console = Console()


def _build_scoring_prompt(rubric: dict, candidates: list) -> str:
    criteria_text = "\n".join(
        f"  - {c['name']} (weight: {c['weight']:.3f}): {c['description']}\n"
        f"    Score 0:  {c['scoring_guide']['0']}\n"
        f"    Score 5:  {c['scoring_guide']['5']}\n"
        f"    Score 10: {c['scoring_guide']['10']}"
        for c in rubric["criteria"]
    )

    candidates_text = json.dumps(candidates, indent=2)

    return f"""You are a rigorous technical hiring assessor. Score each candidate against every rubric criterion.

RUBRIC — {rubric.get('role', 'Role')}:
{criteria_text}

CANDIDATES (each has a stable "id" field):
{candidates_text}

INSTRUCTIONS:
- Score every candidate on EVERY criterion using only integers 0–10.
- 0 = completely absent / disqualifying, 5 = meets basic expectations, 10 = exceptional.
- Base scores strictly on evidence in the candidate profile. Do not infer or assume.
- Compute a weighted_total for each candidate: sum(score * weight) for all criteria, rounded to 2 decimal places.
- Return a JSON object with this exact shape:

{{
  "original_scores": [
    {{
      "candidate_id": "<candidate id e.g. C001>",
      "name": "<candidate name>",
      "scores": {{
        "<criterion name>": <integer 0-10>,
        ...
      }},
      "weighted_total": <float, 2 decimal places>,
      "score_rationale": {{
        "<criterion name>": "<one sentence citing specific evidence>",
        ...
      }}
    }}
  ]
}}

Include ALL {len(candidates)} candidates. Use exact criterion names from the rubric.
"""


def _display_scores(scores_data: dict, rubric: dict) -> None:
    candidates = scores_data["original_scores"]
    criteria_names = [c["name"] for c in rubric["criteria"]]

    table = Table(show_header=True, header_style="bold magenta", expand=True)
    table.add_column("ID", justify="center", min_width=5)
    table.add_column("Candidate", style="bold", min_width=18)
    for name in criteria_names:
        short = name[:12] + ".." if len(name) > 14 else name
        table.add_column(short, justify="center", min_width=6)
    table.add_column("Total", justify="center", style="bold green", min_width=6)

    for c in sorted(candidates, key=lambda x: x["weighted_total"], reverse=True):
        row = [c.get("candidate_id", "—"), c["name"]]
        for criterion in criteria_names:
            row.append(str(c["scores"].get(criterion, "—")))
        row.append(f"{c['weighted_total']:.2f}")
        table.add_row(*row)

    console.print()
    console.print(table)


def score_candidates() -> dict:
    """
    Stage 3: Batch-score all candidates against the approved rubric.
    Idempotent — skips if CANDIDATES_SCORED is already in state.
    """
    require_stage("RUBRIC_APPROVED")

    if is_stage_complete("CANDIDATES_SCORED") and SCORES_FILE.exists():
        console.print("[green]Candidates already scored — loading existing scores.[/green]")
        with SCORES_FILE.open(encoding="utf-8") as f:
            return json.load(f)

    console.print(Panel("[bold]Stage 3: Scoring Candidates[/bold]", style="blue"))

    with open("scoring_rubric.json", encoding="utf-8") as f:
        rubric = json.load(f)
    with open("candidates.json", encoding="utf-8") as f:
        candidates = json.load(f)

    prompt = _build_scoring_prompt(rubric, candidates)

    scores_data = call_llm(
        stage="CANDIDATE_SCORING",
        prompt=prompt,
        input_artifacts={"scoring_rubric": rubric, "candidates": candidates},
        candidate_names_included=True,
        parse_json=True,
        output_artifact="candidate_scores.json",
    )

    # Ensure all entries carry candidate_id; fall back to matching by name if LLM omitted it
    id_by_name = {c["name"]: c["id"] for c in candidates}
    for entry in scores_data["original_scores"]:
        if not entry.get("candidate_id"):
            entry["candidate_id"] = id_by_name.get(entry["name"], "UNKNOWN")

    # Recompute weighted totals in Python to guard against LLM arithmetic errors
    criteria_weights = {c["name"]: c["weight"] for c in rubric["criteria"]}
    for entry in scores_data["original_scores"]:
        total = sum(
            entry["scores"].get(name, 0) * weight
            for name, weight in criteria_weights.items()
        )
        entry["weighted_total"] = round(total, 2)

    # Wrap with provenance metadata; bias fields filled in by later stages
    output = {
        "rubric_ref": {
            "role": rubric.get("role", ""),
            "hash": rubric_hash(rubric),
        },
        "bias_audit_status": "PENDING",
        "flagged_criteria": [],
        "original_scores": scores_data["original_scores"],
        "corrected_scores": None,
        "corrected_differs_from_original": False,
        "final_ranking": [],
    }

    with SCORES_FILE.open("w", encoding="utf-8") as f:
        json.dump(output, f, indent=2)

    mark_stage_complete("CANDIDATES_SCORED")

    _display_scores(output, rubric)
    console.print(f"[green]Scores saved to {SCORES_FILE}[/green]")
    return output
