"""
Stage 1 & 2: Generate a scoring rubric via GPT-4o, then present an interactive
approval loop (approve / edit / regenerate) using rich for readable output.

Scoring scale: 0–10 integers (guides at 0, 5, 10).

On approval, normalises criterion weights so they sum to exactly 1.0, then
writes scoring_rubric.json and marks RUBRIC_GENERATED + RUBRIC_APPROVED.
"""
import hashlib
import json
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table

from llm import call_llm
from state import mark_stage_complete, is_stage_complete

RUBRIC_FILE = Path("scoring_rubric.json")
console = Console()


def rubric_hash(rubric: dict) -> str:
    """Stable SHA-256 fingerprint of the rubric criteria (for scoring provenance)."""
    canonical = json.dumps(rubric.get("criteria", []), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()[:16]


def _build_prompt(job: dict) -> str:
    return f"""You are designing a structured hiring rubric for the following role.

Job Description:
{json.dumps(job, indent=2)}

Generate a rubric with EXACTLY 6 evaluation criteria. Each criterion must be
specific, measurable, and directly relevant to the role's requirements.

SCORING SCALE: 0–10 integers only.
  0 = completely absent / disqualifying
  5 = meets basic expectations
  10 = exceptional, clear top-performer signal

Return a JSON object with this exact shape:
{{
  "role": "<role name>",
  "criteria": [
    {{
      "name": "<criterion name>",
      "description": "<what this measures and why it matters for this role>",
      "weight": <float between 0 and 1, all weights must sum to 1.0>,
      "scoring_guide": {{
        "0": "<what a score-0 candidate looks like — completely absent or disqualifying>",
        "5": "<what a score-5 candidate looks like — meets basic expectations>",
        "10": "<what a score-10 candidate looks like — exceptional, clear signal>"
      }}
    }}
  ]
}}

Requirements:
- Exactly 6 criteria
- Weights must sum to 1.0
- Scoring guide must have keys "0", "5", and "10"
- Be specific to the role — avoid generic criteria like "communication skills"
"""


def _normalise_weights(rubric: dict) -> dict:
    """Ensure criterion weights sum to exactly 1.0."""
    total = sum(c["weight"] for c in rubric["criteria"])
    if total == 0:
        equal = round(1.0 / len(rubric["criteria"]), 4)
        for c in rubric["criteria"]:
            c["weight"] = equal
    else:
        for c in rubric["criteria"]:
            c["weight"] = round(c["weight"] / total, 4)
    # Fix floating-point drift on the last item
    current_sum = sum(c["weight"] for c in rubric["criteria"])
    drift = round(1.0 - current_sum, 4)
    if drift != 0:
        rubric["criteria"][-1]["weight"] = round(rubric["criteria"][-1]["weight"] + drift, 4)
    return rubric


def _display_rubric(rubric: dict) -> None:
    console.print()
    console.print(Panel(
        f"[bold cyan]Scoring Rubric — {rubric.get('role', 'Role')}[/bold cyan]\n"
        f"[dim]Scale: 0–10   Hash: {rubric_hash(rubric)}[/dim]",
        expand=False,
    ))

    table = Table(show_header=True, header_style="bold magenta", expand=True)
    table.add_column("Criterion", style="bold", min_width=22)
    table.add_column("Weight", justify="center", min_width=8)
    table.add_column("Description", min_width=36)
    table.add_column("Score 0", min_width=18)
    table.add_column("Score 5", min_width=18)
    table.add_column("Score 10", min_width=18)

    for c in rubric["criteria"]:
        guide = c.get("scoring_guide", {})
        table.add_row(
            c["name"],
            f"{c['weight']:.3f}",
            c.get("description", ""),
            guide.get("0", ""),
            guide.get("5", ""),
            guide.get("10", ""),
        )

    console.print(table)
    weight_sum = sum(c["weight"] for c in rubric["criteria"])
    console.print(f"  [dim]Weight sum: {weight_sum:.4f}[/dim]")
    console.print()


def _edit_rubric_interactively(rubric: dict) -> dict:
    """Allow the user to edit a single criterion's weight or description."""
    console.print("[yellow]Which criterion would you like to edit? (Enter the number 1–6)[/yellow]")
    for i, c in enumerate(rubric["criteria"], 1):
        console.print(f"  {i}. {c['name']} (weight: {c['weight']:.3f})")

    choice = Prompt.ask("Criterion number", default="1")
    try:
        idx = int(choice) - 1
        if idx < 0 or idx >= len(rubric["criteria"]):
            console.print("[red]Invalid choice. No changes made.[/red]")
            return rubric
    except ValueError:
        console.print("[red]Invalid input. No changes made.[/red]")
        return rubric

    criterion = rubric["criteria"][idx]
    console.print(f"\nEditing: [bold]{criterion['name']}[/bold]")

    field = Prompt.ask(
        "What to edit?",
        choices=["name", "description", "weight", "done"],
        default="done",
    )

    if field == "name":
        criterion["name"] = Prompt.ask("New name", default=criterion["name"])
    elif field == "description":
        criterion["description"] = Prompt.ask("New description", default=criterion["description"])
    elif field == "weight":
        new_weight = Prompt.ask("New weight (will be normalised)", default=str(criterion["weight"]))
        try:
            criterion["weight"] = float(new_weight)
        except ValueError:
            console.print("[red]Invalid weight. No changes made.[/red]")

    rubric = _normalise_weights(rubric)
    return rubric


def generate_rubric() -> dict:
    """
    Stage 1 + 2: Generate rubric via LLM, then run interactive approval loop.
    Skips if both stages are already complete (idempotent on re-run).
    """
    if is_stage_complete("RUBRIC_APPROVED") and RUBRIC_FILE.exists():
        console.print("[green]Rubric already approved — loading existing rubric.[/green]")
        with RUBRIC_FILE.open(encoding="utf-8") as f:
            return json.load(f)

    with open("job_description.json", encoding="utf-8") as f:
        job = json.load(f)

    console.print(Panel("[bold]Stage 1: Generating Scoring Rubric[/bold]", style="blue"))

    prompt = _build_prompt(job)
    rubric = call_llm(
        stage="RUBRIC_GENERATION",
        prompt=prompt,
        input_artifacts={"job_description": job},
        candidate_names_included=False,
        parse_json=True,
        output_artifact="scoring_rubric.json",
    )

    rubric = _normalise_weights(rubric)
    mark_stage_complete("RUBRIC_GENERATED")

    console.print(Panel("[bold]Stage 2: Rubric Approval[/bold]", style="blue"))

    while True:
        _display_rubric(rubric)

        action = Prompt.ask(
            "[bold cyan]Action[/bold cyan]",
            choices=["approve", "edit", "regenerate"],
            default="approve",
        )

        if action == "approve":
            break
        elif action == "edit":
            rubric = _edit_rubric_interactively(rubric)
        elif action == "regenerate":
            console.print("[yellow]Regenerating rubric...[/yellow]")
            rubric = call_llm(
                stage="RUBRIC_REGENERATION",
                prompt=prompt,
                input_artifacts={"job_description": job},
                candidate_names_included=False,
                parse_json=True,
                output_artifact="scoring_rubric.json",
            )
            rubric = _normalise_weights(rubric)

    with RUBRIC_FILE.open("w", encoding="utf-8") as f:
        json.dump(rubric, f, indent=2)

    mark_stage_complete("RUBRIC_APPROVED")
    console.print(f"[green]Rubric saved to {RUBRIC_FILE}  (hash: {rubric_hash(rubric)})[/green]")
    return rubric
