"""Lightweight DLP scrubber for outbound HolmesGPT prompts and responses.

Blocks analyst questions containing obvious secrets or personal data before they
reach an external LLM relay, and redacts accidental secret patterns on output.
"""
import re

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("bearer_token", re.compile(r"(?i)\b(?:bearer|x-api-key)\s*[:=]?\s*[A-Za-z0-9._\-]{16,}")),
    ("api_key_prefix", re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|glpat-[A-Za-z0-9_-]{16,})\b")),
    ("credential_assignment", re.compile(r"(?i)\b(?:password|passwd|secret|api[_-]?key|access[_-]?token|refresh[_-]?token)\s*[:=]\s*\S{6,}")),
    ("private_key_block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("hex_secret", re.compile(r"\b[0-9a-fA-F]{40,}\b")),
)

_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("ru_phone", re.compile(r"(?<!\d)(?:\+7|8)[\s\-()]*(?:\d[\s\-()]*){10}(?!\d)")),
    ("snils", re.compile(r"(?<!\d)\d{3}-\d{3}-\d{3}[\s-]\d{2}(?!\d)")),
    ("passport_rf", re.compile(r"(?i)\bпаспорт\D{0,10}\d{2}\s?\d{2}\s?\d{6}\b")),
    ("card_number", re.compile(r"(?<!\d)(?:\d{4}[\s-]?){3}\d{4}(?!\d)")),
)


def detect_sensitive(text: str) -> list[str]:
    """Return sorted categories of detected secrets or PII without returning values."""
    if not text:
        return []
    found: set[str] = set()
    for category, pattern in (*_SECRET_PATTERNS, *_PII_PATTERNS):
        if pattern.search(text):
            found.add(category)
    return sorted(found)


def redact_secrets(text: str) -> str:
    """Mask secret-like patterns in model output before returning to clients."""
    if not text:
        return text
    redacted = text
    for category, pattern in (*_SECRET_PATTERNS, *_PII_PATTERNS):
        redacted = pattern.sub(f"[REDACTED:{category}]", redacted)
    return redacted
