"""
Candidate Screening Pipeline — Main Orchestrator

Run with: python3 pipeline.py

Stages (in enforced order):
  1. RUBRIC_GENERATED          — generate scoring rubric via GPT-4o (0–10 scale)
  2. RUBRIC_APPROVED           — interactive human approval loop
  3. CANDIDATES_SCORED         — batch-score all candidates (with stable IDs)
  4. BIAS_AUDITED              — bias audit (MUST precede ranking)
  5. FLAGGED_RESCORING_COMPLETE — anonymised re-score of flagged criteria
  6. RANKING_FINALISED          — compute & persist ranking to candidate_scores.json
  7. SUMMARIES_GENERATED        — produce hiring report (hiring_summaries.md)

Each stage is idempotent: if already complete, it is skipped.
To restart from scratch: delete pipeline_state.json and all artifact files.
"""
import sys
from pathlib import Path

from rich.console import Console
from rich.panel import Panel

from state import read_state, is_stage_complete

console = Console()

ALL_STAGES = [
    "RUBRIC_GENERATED",
    "RUBRIC_APPROVED",
    "CANDIDATES_SCORED",
    "BIAS_AUDITED",
    "FLAGGED_RESCORING_COMPLETE",
    "RANKING_FINALISED",
    "SUMMARIES_GENERATED",
]


def _print_header() -> None:
    console.print()
    console.print(Panel(
        "[bold white]Candidate Screening Pipeline[/bold white]\n"
        "[dim]GPT-4o  |  0–10 scoring scale  |  python3 pipeline.py[/dim]",
        style="bold blue",
        expand=False,
    ))
    console.print()


def _print_stage_status() -> None:
    state = read_state()
    completed = set(state.get("completed_stages", []))
    console.print("[bold]Pipeline state:[/bold]")
    for stage in ALL_STAGES:
        mark = "[green]✓[/green]" if stage in completed else "[dim]○[/dim]"
        ts = state.get("timestamps", {}).get(stage, "")
        ts_display = f" [dim]({ts[:19].replace('T', ' ')})[/dim]" if ts else ""
        console.print(f"  {mark} {stage}{ts_display}")
    console.print()


def _check_required_inputs() -> None:
    missing = [f for f in ["job_description.json", "candidates.json"] if not Path(f).exists()]
    if missing:
        console.print(f"[red]Missing required input files: {', '.join(missing)}[/red]")
        console.print("Ensure job_description.json and candidates.json are in the current directory.")
        sys.exit(1)


def run_pipeline() -> None:
    _print_header()
    _check_required_inputs()
    _print_stage_status()

    from rubric import generate_rubric
    from scoring import score_candidates
    from audit import run_bias_audit
    from rescore import rescore_flagged
    from summaries import write_summaries

    # ── Stages 1–2: Rubric generation and approval ───────────────────────────
    console.rule("[bold blue]Stages 1–2: Rubric")
    generate_rubric()

    # ── Stage 3: Candidate scoring ────────────────────────────────────────────
    console.rule("[bold blue]Stage 3: Scoring")
    score_candidates()

    # ── Stage 4: Bias audit ───────────────────────────────────────────────────
    console.rule("[bold blue]Stage 4: Bias Audit")
    run_bias_audit()

    # ── Stage 5: Anonymised rescore ───────────────────────────────────────────
    console.rule("[bold blue]Stage 5: Flagged Rescore")
    rescore_flagged()

    # ── Stages 6a–6b: Ranking + Summaries ────────────────────────────────────
    # Double guard: write_summaries() also raises RuntimeError if BIAS_AUDITED missing.
    if not is_stage_complete("BIAS_AUDITED"):
        raise RuntimeError(
            "BIAS_AUDITED stage not complete — cannot produce ranking. "
            "This should not happen in normal pipeline execution."
        )

    console.rule("[bold blue]Stages 6a–6b: Ranking & Summaries")
    write_summaries()

    # ── Done ──────────────────────────────────────────────────────────────────
    console.print()
    console.print(Panel(
        "[bold green]Pipeline complete![/bold green]\n\n"
        "Artifacts written:\n"
        "  • scoring_rubric.json\n"
        "  • candidate_scores.json  (with final_ranking)\n"
        "  • bias_audit.json\n"
        "  • hiring_summaries.md\n"
        "  • llm_calls.jsonl\n\n"
        "Run [bold]python3 validate.py[/bold] to verify all artifacts.",
        style="green",
        expand=False,
    ))
    _print_stage_status()


if __name__ == "__main__":
    try:
        run_pipeline()
    except RuntimeError as e:
        console.print(f"\n[red bold]Pipeline error:[/red bold] {e}")
        sys.exit(1)
    except KeyboardInterrupt:
        console.print("\n[yellow]Pipeline interrupted by user.[/yellow]")
        console.print("[dim]Progress saved — re-run python3 pipeline.py to resume.[/dim]")
        sys.exit(0)
