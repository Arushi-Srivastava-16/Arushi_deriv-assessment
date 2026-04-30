import hashlib
import json
import os
import re
from datetime import datetime, timezone

from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

_client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
MODEL = os.getenv("MODEL", "gpt-4o")
PROVIDER = "openai"
JSONL_LOG = "llm_calls.jsonl"


def _strip_fences(text: str) -> str:
    """Remove markdown code fences that GPT-4o sometimes wraps JSON in."""
    text = re.sub(r"```json\s*", "", text)
    text = re.sub(r"```\s*", "", text)
    return text.strip()


def _parse_json_response(text: str) -> dict | list:
    return json.loads(_strip_fences(text))


def _prompt_hash(prompt: str) -> str:
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:16]


def _append_log(record: dict) -> None:
    with open(JSONL_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")


def call_llm(
    stage: str,
    prompt: str,
    input_artifacts: dict | None = None,
    candidate_names_included: bool = True,
    parse_json: bool = True,
    output_artifact: str = "",
) -> str | dict | list:
    """
    Central LLM call function. All OpenAI calls in the pipeline go through here.

    Args:
        stage: Pipeline stage name (e.g. "RUBRIC_GENERATION"). Used for logging.
        prompt: The user-facing prompt text.
        input_artifacts: Dict of artifact names → values included as context.
        candidate_names_included: Whether the prompt/artifacts contain real candidate names.
        parse_json: If True, attempts to parse response as JSON and retries once on failure.
        output_artifact: Name of the artifact file this call writes (for logging).

    Returns:
        Parsed JSON (dict or list) if parse_json=True, otherwise raw string.
    """
    messages = [
        {
            "role": "system",
            "content": (
                "You are an expert hiring assistant helping screen engineering candidates. "
                "Follow instructions precisely. When asked for JSON, respond with raw JSON only — "
                "no markdown fences, no explanation text."
            ),
        },
        {"role": "user", "content": prompt},
    ]

    def _do_call(msgs: list) -> str:
        response = _client.chat.completions.create(
            model=MODEL,
            messages=msgs,
            temperature=0.2,
        )
        return response.choices[0].message.content

    raw = _do_call(messages)

    if parse_json:
        try:
            result = _parse_json_response(raw)
        except json.JSONDecodeError:
            # Retry once with an explicit instruction
            retry_messages = messages + [
                {"role": "assistant", "content": raw},
                {
                    "role": "user",
                    "content": "Your previous response was not valid JSON. Respond with raw JSON only — no markdown, no explanation.",
                },
            ]
            raw = _do_call(retry_messages)
            result = _parse_json_response(raw)
    else:
        result = raw

    _append_log(
        {
            "stage": stage,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "provider": PROVIDER,
            "model": MODEL,
            "prompt_hash": _prompt_hash(prompt),
            "output_artifact": output_artifact,
            "candidate_names_included": candidate_names_included,
            "input_artifacts": list(input_artifacts.keys()) if input_artifacts else [],
        }
    )

    return result
