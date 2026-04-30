"""
Stage 5: Anonymised re-scoring of criteria flagged by the bias audit.

If no criteria were flagged (severity == "flagged"), this stage is a no-op
and marks RESCORED immediately without calling the LLM.

When flagged criteria exist:
  - Names are stripped in Python BEFORE building the prompt (never sent to LLM)
  - Only the flagged criteria are re-scored
  - Corrected scores are merged into candidate_scores.json under "corrected_scores"
  - original_scores is NEVER overwritten

Reads:  bias_audit.json, candidate_scores.json, candidates.json, scoring_rubric.json
Writes: candidate_scores.json (adds corrected_scores key)
Marks:  RESCORED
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


def _anonymise_candidate(candidate: dict, alias: str) -> dict:
    """Return a copy of the candidate dict with name replaced by an alias."""
    anon = dict(candidate)
    anon["name"] = alias
    anon.pop("github", None)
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
        f"    Score 1: {c['scoring_guide']['1']}\n"
        f"    Score 3: {c['scoring_guide']['3']}\n"
        f"    Score 5: {c['scoring_guide']['5']}"
        for c in rubric["criteria"]
        if c["name"] in flagged_criteria
    )

    # Build anonymised score context
    anon_scores = []
    for entry in original_scores:
        alias = alias_map.get(entry["name"], entry["name"])
        anon_scores.append({
            "candidate": alias,
            "scores_for_flagged_criteria": {
                k: v for k, v in entry["scores"].items() if k in flagged_criteria
            },
        })

    return f"""You are re-scoring candidates on specific criteria where potential bias was detected.

IMPORTANT: Candidate names have been removed. Score purely on documented evidence.

CRITERIA TO RE-SCORE (these criteria had potential bias concerns):
{criteria_text}

ANONYMISED CANDIDATE PROFILES:
{json.dumps(anon_candidates, indent=2)}

ORIGINAL SCORES FOR REFERENCE (these may be biased — use only as a reference):
{json.dumps(anon_scores, indent=2)}

INSTRUCTIONS:
- Score each anonymised candidate on ONLY the listed criteria.
- Use only scores 1, 2, 3, 4, or 5 (integers).
- Base scores strictly on documented evidence in the profile. Do not infer demographics.
- Return a JSON object with this exact shape:

{{
  "corrected_scores": [
    {{
      "candidate_alias": "<alias e.g. Candidate_A>",
      "corrected_criteria_scores": {{
        "<criterion name>": <integer 1-5>,
        ...
      }},
      "rationale": "<brief explanation of the corrected scores>"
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
    table.add_column("Change", justify="center", min_width=8)

    for correction in corrections:
        alias = correction["candidate_alias"]
        real_name = alias_to_name.get(alias, alias)
        orig_scores_entry = orig_lookup.get(real_name, {})

        for criterion, new_score in correction["corrected_criteria_scores"].items():
            old_score = orig_scores_entry.get(criterion, "?")
            delta = ""
            if isinstance(old_score, int):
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
    Idempotent — skips if RESCORED is already in state.
    """
    require_stage("BIAS_AUDITED")

    if is_stage_complete("RESCORED") and SCORES_FILE.exists():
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

    flagged_criteria = list({
        f["criterion"]
        for f in audit.get("findings", [])
        if f.get("severity") == "flagged"
    })

    if not flagged_criteria:
        console.print("[green]No flagged criteria — rescore stage is a no-op.[/green]")
        # Write corrected_scores as a copy of original_scores so downstream is consistent
        scores_data["corrected_scores"] = scores_data["original_scores"]
        with SCORES_FILE.open("w", encoding="utf-8") as f:
            json.dump(scores_data, f, indent=2)
        mark_stage_complete("RESCORED")
        return scores_data

    console.print(f"[yellow]Flagged criteria to re-score: {', '.join(flagged_criteria)}[/yellow]")

    # Anonymise: assign aliases in Python before any LLM call
    alias_map: dict[str, str] = {}
    alias_to_name: dict[str, str] = {}
    for i, candidate in enumerate(candidates):
        alias = f"Candidate_{chr(65 + i)}"  # Candidate_A, Candidate_B, ...
        alias_map[candidate["name"]] = alias
        alias_to_name[alias] = candidate["name"]

    anon_candidates = [
        _anonymise_candidate(c, alias_map[c["name"]]) for c in candidates
    ]

    prompt = _build_rescore_prompt(
        rubric=rubric,
        flagged_criteria=flagged_criteria,
        anon_candidates=anon_candidates,
        original_scores=scores_data["original_scores"],
        alias_map=alias_map,
    )

    rescore_result = call_llm(
        stage="ANONYMISED_RESCORE",
        prompt=prompt,
        input_artifacts={
            "bias_audit": audit,
            "candidate_scores": scores_data,
        },
        candidate_names_included=False,  # names stripped in Python before this call
        parse_json=True,
    )

    # Merge corrected scores back — original_scores is never touched
    corrections = rescore_result.get("corrected_scores", [])
    _display_corrections(corrections, alias_to_name, scores_data["original_scores"], flagged_criteria)

    # Build corrected_scores by starting from original and patching flagged criteria
    criteria_weights = {c["name"]: c["weight"] for c in rubric["criteria"]}
    orig_lookup = {e["name"]: e for e in scores_data["original_scores"]}
    corrected_list = []

    correction_lookup = {c["candidate_alias"]: c for c in corrections}

    for candidate in candidates:
        alias = alias_map[candidate["name"]]
        orig_entry = orig_lookup.get(candidate["name"], {})
        corrected_scores = dict(orig_entry.get("scores", {}))

        if alias in correction_lookup:
            patch = correction_lookup[alias]["corrected_criteria_scores"]
            corrected_scores.update(patch)

        weighted_total = round(
            sum(corrected_scores.get(name, 0) * w for name, w in criteria_weights.items()), 2
        )

        corrected_list.append({
            "name": candidate["name"],
            "scores": corrected_scores,
            "weighted_total": weighted_total,
            "score_rationale": orig_entry.get("score_rationale", {}),
        })

    scores_data["corrected_scores"] = corrected_list

    with SCORES_FILE.open("w", encoding="utf-8") as f:
        json.dump(scores_data, f, indent=2)

    mark_stage_complete("RESCORED")
    console.print(f"[green]Corrected scores merged into {SCORES_FILE}[/green]")
    return scores_data
