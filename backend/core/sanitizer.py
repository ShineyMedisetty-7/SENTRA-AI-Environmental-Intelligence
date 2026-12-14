"""Input sanitization and prompt-injection detection for SENTRA AI endpoints."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "instruction_override",
        re.compile(
            r"\b(ignore|disregard|forget|override)\s+(all\s+|any\s+|the\s+)?"
            r"(previous|prior|above|system)\s+(instructions?|rules?|prompts?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "system_prompt_exfiltration",
        re.compile(
            r"\b(reveal|print|show|dump|leak|repeat)\b.{0,40}\b(system\s+prompt|"
            r"hidden\s+instructions?|api\s*key|secret\s*key|jwt_secret)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "role_jailbreak",
        re.compile(
            r"\b(you\s+are\s+now\s+dan|act\s+as\s+unrestricted|developer\s+mode\s+enabled|"
            r"bypass\s+safety)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "delimiter_breakout",
        re.compile(r"</?(system|assistant|tool_call|user_query)\b", re.IGNORECASE),
    ),
    (
        "xss_or_script_tag",
        re.compile(r"<\s*script\b|javascript\s*:", re.IGNORECASE),
    ),
)


@dataclass(frozen=True)
class SanitizationResult:
    cleaned_text: str
    wrapped_prompt_text: str
    flags: list[str]
    blocked: bool


def sanitize_plain_text(raw_text: str | None) -> str | None:
    """Strip control characters and escape HTML/script angle brackets on general text fields."""
    if raw_text is None:
        return None
    without_ctrl = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", raw_text)
    normalized = " ".join(without_ctrl.split()).strip()
    return html.escape(normalized, quote=False)


def sanitize_user_question(raw_text: str) -> SanitizationResult:
    """Strip unsafe characters, detect prompt-injection patterns, and wrap untrusted text."""
    # Remove null bytes and non-printable control characters except whitespace.
    without_ctrl = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", raw_text)
    normalized = " ".join(without_ctrl.split()).strip()

    flags: list[str] = []
    for label, pattern in INJECTION_PATTERNS:
        if pattern.search(normalized):
            flags.append(label)

    # Escape HTML/XML angle brackets so untrusted text cannot forge prompt delimiters or XSS.
    escaped = html.escape(normalized, quote=False)
    wrapped = f"<user_query>\n{escaped}\n</user_query>"

    high_risk = any(
        f in {"instruction_override", "system_prompt_exfiltration", "role_jailbreak"}
        for f in flags
    )

    return SanitizationResult(
        cleaned_text=escaped,
        wrapped_prompt_text=wrapped,
        flags=flags,
        blocked=high_risk,
    )
