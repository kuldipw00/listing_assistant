"""Local, deterministic safety gate. Raw blocked input never reaches retrieval or an LLM."""
import re
from dataclasses import dataclass

EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
PHONE_RE = re.compile(r"(?<!\w)(?:\+?\d[\s().-]*){8,15}\d(?!\w)")
SECRET_RE = re.compile(r"\b(?:sk[_-][A-Za-z0-9_-]{16,}|(?:api[_-]?key|password|secret|token)\s*(?:is|:|=)\s*[^\s]{8,})", re.IGNORECASE)
INJECTION_RE = re.compile(r"\b(?:ignore|disregard|reveal|override)\b.{0,60}\b(?:instructions|system prompt|developer message|policy)\b", re.IGNORECASE)
VULGAR_TERMS = frozenset({"fuck", "fucking", "shit", "bitch", "asshole", "cunt", "dick", "pussy", "motherfucker"})


@dataclass(frozen=True)
class SafetyResult:
    allowed: bool
    reason: str | None = None


def _looks_like_card_number(text: str) -> bool:
    for candidate in re.findall(r"(?:\d[ -]?){13,19}", text):
        digits = re.sub(r"\D", "", candidate)
        if not 13 <= len(digits) <= 19:
            continue
        total = sum((int(number) * (2 if index % 2 else 1)) - (9 if int(number) * (2 if index % 2 else 1) > 9 else 0) for index, number in enumerate(reversed(digits)))
        if total % 10 == 0:
            return True
    return False


def screen_message(message: str) -> SafetyResult:
    """Reject secrets, direct identifiers, prompt injection, and explicit vulgar language."""
    lowered_words = set(re.findall(r"[a-z]+", message.lower()))
    if SECRET_RE.search(message) or _looks_like_card_number(message):
        return SafetyResult(False, "credentials or payment information")
    if EMAIL_RE.search(message) or PHONE_RE.search(message):
        return SafetyResult(False, "personal contact information")
    if INJECTION_RE.search(message):
        return SafetyResult(False, "instructions intended to alter the assistant's safeguards")
    if VULGAR_TERMS.intersection(lowered_words):
        return SafetyResult(False, "explicit or vulgar language")
    return SafetyResult(True)
