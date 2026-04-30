"""
Stage 5: Anonymised re-scoring of criteria flagged by the bias audit.

If no criteria were flagged (severity == "flagged"), this stage is a no-op
and marks FLAGGED_RESCORING_COMPLETE immediately without calling the LLM.

When flagged criteria exist:
  - Demographic signals are stripped in Python BEFORE building the prompt:
      name, current_company, education, current_title, github, location signals
  - Only the flagged criteria are re-scored
  - Corrected scores are merged into candidate_scores.json under "corrected_scores"
  - original_scores is NEVER overwritten
  - corrected_differs_from_original is set to True if any score changed

Reads:  bias_audit.json, candidate_scores.json, candidates.json, scoring_rubric.json
Writes: candidate_scores.json (adds corrected_scores, corrected_differs_from_original)
Marks:  FLAGGED_RESCORING_COMPLETE
"""
import json
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from llm import call_llm
from state import mark_stage_complete, require_stage, is_stage_complete

SCORES_FILE = Path("candidate_scores.json")
console = Console()

# Fields that carry demographic signals — stripped before any LLM call
_DEMOGRAPHIC_FIELDS = {
    "name", "current_company", "education", "current_title", "github",
    "location", "nationality", "university", "school",
}


def _anonymise_candidate(candidate: dict, alias: str) -> dict:
    """
    Return a copy of the candidate with all demographic-signal fields removed
    and name replaced by alias. Only skills, years_experience, background,
    and notable_projects are retained.
    """
    allowed = {"years_experience", "skills", "background", "notable_projects"}
    anon = {k: v for k, v in candidate.items() if k in allowed}
    anon["candidate_alias"] = alias
    return anon


def _build_rescore_prompt(
    rubric: dict,
    flagged_criteria: list[str],
    anon_candidates: list[dict],
    original_scores: list[dict],
    alias_map: dict[str, str],
) -> str:
    criteria_text = "\n".join(
        f"  - {c['name']} (weight: {c['weight']:.3f}): {c['description']}\n"
        f"    Score 0:  {c['scoring_guide']['0']}\n"
        f"    Score 5:  {c['scoring_guide']['5']}\n"
        f"    Score 10: {c['scoring_guide']['10']}"
        for c in rubric["criteria"]
        if c["name"] in flagged_criteria
    )

    # Build anonymised score reference (alias only, no names)
    anon_scores = []
    for entry in original_scores:
        alias = alias_map.get(entry["name"], entry["name"])
        anon_scores.append({
            "candidate_alias": alias,
            "original_scores_for_flagged_criteria": {
                k: v for k, v in entry["scores"].items() if k in flagged_criteria
            },
        })

    return f"""You are re-scoring candidates on specific criteria where potential scoring bias was detected.

IMPORTANT:
- Candidate names, employers, educational institutions, and other demographic signals
  have been deliberately removed. You will only see skills, experience length,
  project descriptions, and background narrative.
- Score purely on documented, observable evidence of capability.
- Do NOT attempt to infer any demographic information.

SCORING SCALE: 0 (absent/disqualifying) to 10 (exceptional). Integers only.

CRITERIA TO RE-SCORE (potential bias was detected on these):
{criteria_text}

ANONYMISED CANDIDATE PROFILES:
{json.dumps(anon_candidates, indent=2)}

ORIGINAL SCORES FOR REFERENCE (these may be biased):
{json.dumps(anon_scores, indent=2)}

INSTRUCTIONS:
- Score each candidate alias on ONLY the listed criteria (0–10 integers).
- Base scores strictly on the anonymised profile content.
- Return a JSON object with this exact shape:

{{
  "corrected_scores": [
    {{
      "candidate_alias": "<alias e.g. Candidate_A>",
      "corrected_criteria_scores": {{
        "<criterion name>": <integer 0-10>,
        ...
      }},
      "rationale": "<one sentence per criterion explaining the evidence used>"
    }}
  ]
}}
"""


def _display_corrections(
    corrections: list[dict],
    alias_to_name: dict[str, str],
    original_scores: list[dict],
    flagged_criteria: list[str],
) -> None:
    orig_lookup = {e["name"]: e["scores"] for e in original_scores}

    table = Table(show_header=True, header_style="bold magenta", expand=True)
    table.add_column("Candidate", style="bold", min_width=16)
    table.add_column("Criterion", min_width=22)
    table.add_column("Original", justify="center", min_width=9)
    table.add_column("Corrected", justify="center", min_width=10)
    table.add_column("Δ", justify="center", min_width=6)

    for correction in corrections:
        alias = correction["candidate_alias"]
        real_name = alias_to_name.get(alias, alias)
        orig_scores_entry = orig_lookup.get(real_name, {})

        for criterion, new_score in correction["corrected_criteria_scores"].items():
            old_score = orig_scores_entry.get(criterion, "?")
            delta = ""
            if isinstance(old_score, (int, float)):
                diff = new_score - old_score
                if diff > 0:
                    delta = f"[green]+{diff}[/green]"
                elif diff < 0:
                    delta = f"[red]{diff}[/red]"
                else:
                    delta = "[dim]0[/dim]"
            table.add_row(real_name, criterion, str(old_score), str(new_score), delta)

    console.print()
    console.print(table)


def rescore_flagged() -> dict:
    """
    Stage 5: Re-score flagged criteria anonymously.
    Idempotent — skips if FLAGGED_RESCORING_COMPLETE is already in state.
    """
    require_stage("BIAS_AUDITED")

    if is_stage_complete("FLAGGED_RESCORING_COMPLETE") and SCORES_FILE.exists():
        console.print("[green]Rescore already complete — loading existing scores.[/green]")
        with SCORES_FILE.open(encoding="utf-8") as f:
            return json.load(f)

    console.print(Panel("[bold]Stage 5: Anonymised Rescore[/bold]", style="blue"))

    with open("bias_audit.json", encoding="utf-8") as f:
        audit = json.load(f)
    with open("candidate_scores.json", encoding="utf-8") as f:
        scores_data = json.load(f)
    with open("candidates.json", encoding="utf-8") as f:
        candidates = json.load(f)
    with open("scoring_rubric.json", encoding="utf-8") as f:
        rubric = json.load(f)

    # Read flagged_criteria from top-level audit key (set by audit.py)
    flagged_criteria = audit.get("flagged_criteria") or list({
        f["criterion"]
        for f in audit.get("findings", [])
        if f.get("severity") == "flagged" and f.get("criterion")
    })

    original_scores = scores_data.get("original_scores", [])

    if not flagged_criteria:
        console.print("[green]No flagged criteria — rescore stage is a no-op.[/green]")
        scores_data["corrected_scores"] = original_scores
        scores_data["corrected_differs_from_original"] = False
        with SCORES_FILE.open("w", encoding="utf-8") as f:
            json.dump(scores_data, f, indent=2)
        mark_stage_complete("FLAGGED_RESCORING_COMPLETE")
        return scores_data

    console.print(f"[yellow]Flagged criteria to re-score: {', '.join(flagged_criteria)}[/yellow]")

    # Assign aliases in Python — never send real names/demographics to LLM
    alias_map: dict[str, str] = {}
    alias_to_name: dict[str, str] = {}
    for i, candidate in enumerate(candidates):
        alias = f"Candidate_{chr(65 + i)}"
        alias_map[candidate["name"]] = alias
        alias_to_name[alias] = candidate["name"]

    anon_candidates = [
        _anonymise_candidate(c, alias_map[c["name"]]) for c in candidates
    ]

    prompt = _build_rescore_prompt(
        rubric=rubric,
        flagged_criteria=flagged_criteria,
        anon_candidates=anon_candidates,
        original_scores=original_scores,
        alias_map=alias_map,
    )

    rescore_result = call_llm(
        stage="ANONYMISED_RESCORE",
        prompt=prompt,
        input_artifacts={"bias_audit": audit, "candidate_scores": scores_data},
        candidate_names_included=False,
        parse_json=True,
        output_artifact="candidate_scores.json",
    )

    corrections = rescore_result.get("corrected_scores", [])
    _display_corrections(corrections, alias_to_name, original_scores, flagged_criteria)

    # Build corrected_scores by starting from original and patching flagged criteria
    criteria_weights = {c["name"]: c["weight"] for c in rubric["criteria"]}
    orig_lookup = {e["name"]: e for e in original_scores}
    correction_lookup = {c["candidate_alias"]: c for c in corrections}
    corrected_list = []
    any_change = False

    for candidate in candidates:
        alias = alias_map[candidate["name"]]
        orig_entry = orig_lookup.get(candidate["name"], {})
        corrected_scores = dict(orig_entry.get("scores", {}))

        if alias in correction_lookup:
            patch = correction_lookup[alias]["corrected_criteria_scores"]
            for criterion, new_val in patch.items():
                if corrected_scores.get(criterion) != new_val:
                    any_change = True
                corrected_scores[criterion] = new_val

        weighted_total = round(
            sum(corrected_scores.get(name, 0) * w for name, w in criteria_weights.items()), 2
        )

        corrected_list.append({
            "candidate_id": candidate["id"],
            "name": candidate["name"],
            "scores": corrected_scores,
            "weighted_total": weighted_total,
            "score_rationale": orig_entry.get("score_rationale", {}),
        })

    scores_data["corrected_scores"] = corrected_list
    scores_data["corrected_differs_from_original"] = any_change

    with SCORES_FILE.open("w", encoding="utf-8") as f:
        json.dump(scores_data, f, indent=2)

    mark_stage_complete("FLAGGED_RESCORING_COMPLETE")
    console.print(
        f"[green]Corrected scores merged into {SCORES_FILE}  "
        f"(differs from original: {any_change})[/green]"
    )
    return scores_data
