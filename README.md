# Candidate Screening Pipeline

A Python CLI pipeline that screens job candidates through sequential GPT-4o stages with strict stage-gate enforcement, a built-in bias audit, and a standalone validator.

## How It Works

```
job_description.json  ──┐
candidates.json       ──┴─► pipeline.py ──► hiring_summaries.md
                                │
                                ├── scoring_rubric.json      (Stage 1–2)
                                ├── candidate_scores.json    (Stage 3, 5, 6a)
                                ├── bias_audit.json          (Stage 4)
                                ├── pipeline_state.json      (stage gates)
                                └── llm_calls.jsonl          (audit log)
```

### Pipeline Stages

| Stage | State Key | Description |
|-------|-----------|-------------|
| 1 | `RUBRIC_GENERATED` | GPT-4o generates a 6-criterion rubric (0–10 scoring scale) |
| 2 | `RUBRIC_APPROVED` | Interactive terminal loop: approve / edit / regenerate |
| 3 | `CANDIDATES_SCORED` | All candidates scored in one batch call; weighted totals recomputed in Python |
| 4 | `BIAS_AUDITED` | GPT-4o audits scores for bias — **required before any ranking** |
| 5 | `FLAGGED_RESCORING_COMPLETE` | Flagged criteria re-scored with demographics stripped in Python |
| 6a | `RANKING_FINALISED` | Ranking computed and persisted to `candidate_scores.json` |
| 6b | `SUMMARIES_GENERATED` | Top-3 summaries + interview Qs + cohort analysis + counter-pick |

**Key constraint:** `RANKING_FINALISED` cannot proceed until `BIAS_AUDITED` is in state.
Calling `write_summaries()` directly without the audit raises a hard `RuntimeError`.

---

## Setup

### 1. Prerequisites

- Python 3.11+
- An OpenAI API key with access to `gpt-4o`

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

### 3. Configure environment

```bash
cp .env.example .env
# Edit .env and set: OPENAI_API_KEY=sk-...
```

---

## Running the Pipeline

```bash
python3 pipeline.py
```

The pipeline is **resumable** — if interrupted, re-run the same command. Completed stages are skipped automatically based on `pipeline_state.json`.

To restart from scratch:

```bash
rm -f pipeline_state.json scoring_rubric.json candidate_scores.json \
       bias_audit.json hiring_summaries.md llm_calls.jsonl
python3 pipeline.py
```

---

## Validating Artifacts

After a successful run:

```bash
python3 validate.py
```

Validation checks:
- All required artifact files exist
- `scoring_rubric.json` has exactly 6 criteria, weights sum to 1.0, 0–10 scale (guide keys 0/5/10)
- `llm_calls.jsonl` has ≥4 records with required stage names; each record has `provider`, `prompt_hash`, `output_artifact`
- `bias_audit.json` timestamp precedes `RANKING_FINALISED` timestamp in state
- Bias audit findings use correct schema: `bias_type`, `affected_candidates` (IDs), `evidence`, `severity` ∈ {flagged, watch, clear}
- Flagged criteria have both `original_scores` and `corrected_scores` entries
- `candidate_scores.json` has `rubric_ref`, `bias_audit_status`, `final_ranking`, `corrected_differs_from_original`
- Rubric hash in `candidate_scores.json` matches `scoring_rubric.json`
- `BIAS_AUDITED` timestamp precedes `RANKING_FINALISED` timestamp in state
- All 7 pipeline stages are recorded as complete

---

## File Reference

| File | Role |
|------|------|
| `pipeline.py` | Main orchestrator — `python3 pipeline.py` |
| `llm.py` | All OpenAI calls; JSONL logging with provider/prompt_hash/output_artifact |
| `state.py` | Read/write `pipeline_state.json` |
| `rubric.py` | Stages 1–2: rubric generation + rich approval loop + weight normalisation |
| `scoring.py` | Stage 3: batch candidate scoring (0–10 scale, stable IDs) |
| `audit.py` | Stage 4: bias audit with bias_type/affected_candidates/evidence schema |
| `rescore.py` | Stage 5: full demographic strip + anonymised re-scoring |
| `summaries.py` | Stages 6a–6b: ranking finalisation + hiring report |
| `validate.py` | Standalone validator — 9 groups of checks |
| `job_description.json` | Input: role definition |
| `candidates.json` | Input: candidate profiles (each has stable `id` field) |
| `pipeline_state.json` | Written by pipeline: stage completion + timestamps |
| `llm_calls.jsonl` | Append-only log of every LLM call |

---

## Scoring Scale

All rubric criteria use a **0–10 integer scale**:
- **0** — completely absent / disqualifying
- **5** — meets basic expectations
- **10** — exceptional, clear top-performer signal

## Hiring Report Format

The `hiring_summaries.md` report contains:
- **Top 3 Summaries**: strengths mapped to JD requirements, gaps with criticality (Critical / Important / Minor), 3 interview focus areas, hire confidence (`Strong Yes | Yes | Maybe | No`), one-sentence justification
- **Interview Questions**: 5 mixed technical + behavioural questions for the **#1 ranked candidate only**
- **Cohort Analysis**: 3–4 paragraphs on pool quality, patterns, talent market insights
- **Stretch Counter-Pick**: argues for the **lowest-ranked candidate** specifically

## Bias Audit Schema

`bias_audit.json` findings use:

```json
{
  "bias_type": "name_inference | institution_prestige | origin_inference | ...",
  "affected_candidates": ["C001", "C003"],
  "criterion": "<rubric criterion name>",
  "evidence": "<specific observation from profiles/scores>",
  "severity": "flagged | watch | clear"
}
```

Flagged criteria trigger an anonymised re-score in Stage 5.

---

## Sample Run Output

The following results were generated from the included sample inputs (`job_description.json`, `candidates.json`) on 2026-04-30.

### Final Ranking (Senior Backend Engineer)

| Rank | ID | Candidate | Weighted Score |
|------|----|-----------|---------------|
| 🥇 1 | C001 | Priya Nair | 8.75 / 10 |
| 🥈 2 | C004 | James Thornton | 7.75 / 10 |
| 🥉 3 | C002 | Marcus Williams | 5.75 / 10 |
| 4 | C005 | Aisha Kamara | 5.00 / 10 |
| 5 | C003 | Sofia Reyes | 4.00 / 10 |

### Bias Audit Summary

> "The scoring generally aligns with merit-based criteria, but there are minor concerns regarding potential bias in some areas."

- **Flagged**: 0 criteria (no re-scoring required)
- **Watch**: 3 concerns noted (name_inference × 1, institution_prestige × 1, origin_inference × 1)
- `corrected_differs_from_original`: `false` — original scores used for ranking

### Stage Timestamps (UTC)

| Stage | Completed At |
|-------|-------------|
| RUBRIC_GENERATED | 2026-04-30 16:23:54 |
| RUBRIC_APPROVED | 2026-04-30 16:25:07 |
| CANDIDATES_SCORED | 2026-04-30 16:25:17 |
| BIAS_AUDITED | 2026-04-30 16:25:22 |
| FLAGGED_RESCORING_COMPLETE | 2026-04-30 16:25:22 |
| RANKING_FINALISED | 2026-04-30 16:25:22 |
| SUMMARIES_GENERATED | 2026-04-30 16:25:35 |

Validation result: **30/30 checks passed** (`python3 validate.py`).

Full terminal session (pipeline run + validation output) is saved in [`terminal_output.txt`](terminal_output.txt).

---

## Edge Cases Handled

| Issue | Handling |
|-------|---------|
| LLM returns JSON wrapped in markdown fences | Stripped via regex before `json.loads()` |
| LLM returns malformed JSON | Retry once with explicit "raw JSON only" instruction |
| Rubric weights don't sum to 1.0 after user edits | Normalised automatically in Python |
| LLM arithmetic errors in weighted totals | Recomputed in Python after scoring and re-scoring |
| Ranking called before bias audit | Hard `RuntimeError` in both `pipeline.py` and `summaries.py` |
| No flagged criteria in audit | Rescore stage is no-op; `corrected_differs_from_original = False` |
| Pipeline interrupted mid-run | Resumable via `pipeline_state.json`; completed stages are skipped |
| LLM omits candidate_id in scoring output | Python falls back to name→id lookup from candidates.json |
