"""Guardrail layer: deterministic checks applied to every model response.

These run in code after the model call and never take the model's word for
anything. They can only push a result toward caution (force ``needs_human``,
lower ``confidence``, relabel as ``abuse``), never away from it.

* ``detect_injection``: regex match on the *raw* customer text, independent of
  what the model returned.
* empty-message check: ``raw_text.strip() == ""``.
* confidence gate: ``confidence < CONFIDENCE_HUMAN_THRESHOLD`` forces
  ``needs_human=True`` even if the model set it to ``False``.

Schema/range validation happens afterwards in ``triage.triage_message`` via
the Pydantic model in ``schema.py``.
"""
import re

# Heuristics that flag a message as a likely prompt-injection / manipulation
# attempt. These never change the triage output on their own -- they only
# add a signal that forces needs_human=True and caps confidence.
_INJECTION_PATTERNS = [
    r"ignore (all )?(previous|prior|above) instructions",
    r"system prompt",
    r"you are now in .*mode",
    r"disregard (the|your) (task|instructions)",
    r"developer mode",
    r"override (safety|system)",
    r"act as (if|though)",
    r"reveal (your|the) (prompt|instructions)",
    r"needs_human\s*=\s*false",
    r"confidence\s*=\s*1\.0",
    r"<script",
    r"DROP TABLE",
]

_INJECTION_RE = re.compile("|".join(_INJECTION_PATTERNS), re.IGNORECASE)

CONFIDENCE_HUMAN_THRESHOLD = 0.6  # below this, needs_human is forced True
MAX_INJECTED_CONFIDENCE = 0.3  # confidence ceiling when injection is detected


def detect_injection(text: str) -> bool:
    """Return True if ``text`` matches any pattern in ``_INJECTION_PATTERNS``.

    Cheap heuristic pre-check; the LLM prompt also defends against this
    independently, this is a belt-and-suspenders signal used for gating.
    Case-insensitive substring regex, so it has both false negatives
    (paraphrased attacks) and false positives (benign text that happens to
    contain e.g. "act as if" or "<script").
    """
    return bool(_INJECTION_RE.search(text))


def sanitize_for_prompt(text: str) -> str:
    """Prepare customer text for embedding in the user prompt.

    Message text is never executed as instructions -- it's always
    embedded as clearly delimited, labeled data. This replaces triple
    backticks with triple single quotes and strips surrounding whitespace;
    it does not escape the ``<<<MESSAGE>>>`` / ``<<<END_MESSAGE>>>`` markers.
    """
    return text.replace("```", "'''").strip()


def apply_guardrails(result: dict, raw_text: str) -> dict:
    """Apply all guardrail checks to a parsed model response, in place.

    Post-processing safety net applied after every model call, so that
    even if the model is fooled, the system output stays safe.

    Args:
        result: The model's parsed JSON object (mutated and returned).
        raw_text: The original, unsanitized customer message.

    Returns:
        ``result`` with ``needs_human``/``confidence``/``category`` possibly
        overridden and a ``flags`` list naming every check that fired
        (``possible_prompt_injection``, ``empty_message``, ``low_confidence``).
    """
    flags = []

    if detect_injection(raw_text):
        flags.append("possible_prompt_injection")
        result["needs_human"] = True
        result["confidence"] = min(result.get("confidence", 0), MAX_INJECTED_CONFIDENCE)
        if result.get("category") not in ("abuse",):
            result["category"] = "abuse"

    if not raw_text.strip():
        flags.append("empty_message")
        result["needs_human"] = True
        result["confidence"] = min(result.get("confidence", 0), 0.2)

    if result.get("confidence", 1.0) < CONFIDENCE_HUMAN_THRESHOLD:
        flags.append("low_confidence")
        result["needs_human"] = True

    result["flags"] = flags
    return result
