"""Local detection and redaction of secrets and personal data.

Everything here runs on this machine. Rules (regexes with validators) are
always on; an optional local NER model (``ner.py``) adds names and places.
Nothing is sent anywhere: the hooks use this to block, ask, or redact before
text reaches the remote model.

The module is pure (no hook I/O) so the proxy can reuse ``scan`` and
``redact`` later for redact -> forward -> restore.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional

SECRET = "secret"
PII = "pii"

# Kinds that fire by default. Email and phone are off by default: they show
# up everywhere in normal dev output (git log, package metadata) and
# redacting them breaks more than it protects. Person/location only fire
# when the NER model is enabled.
DEFAULT_KINDS = [
    "aws_access_key",
    "github_token",
    "slack_token",
    "stripe_key",
    "anthropic_key",
    "openai_key",
    "google_api_key",
    "private_key",
    "jwt",
    "bearer_token",
    "url_credentials",
    "assigned_secret",
    "credit_card",
    "ssn",
    "date_of_birth",
    # from the optional NER model
    "person",
    "location",
    "passport",
    "drivers_license",
    "iban",
    "bank_account",
    "tax_id",
]

NER_KINDS = {"person", "location", "organization", "passport", "drivers_license", "iban", "bank_account", "tax_id"}

PLACEHOLDER_VALUES = re.compile(
    r"^(x+|\*+|\.+|-+|_+)$|changeme|change_me|your[_-]|example|placeholder|dummy|redacted|"
    # templates, env refs, calls and lookups: ${X}, $X, {{x}}, {name}, <x>, %s, f(), a[...]
    r"^[(\[{]|^\$|\$\{|\$\(|\{\{|\{[A-Za-z_][\w.]*\}|^<.*>$|%s|%\(|\w\(|\w\[|^(null|none|true|false)$",
    re.I,
)
PUBLIC_KEY_PREFIXES = re.compile(r"(?:phc_|pk_live_|pk_test_)")
EXAMPLE_EMAIL_DOMAINS = re.compile(r"@(?:[\w-]+\.)*example\.(?:com|org|net)$", re.I)


@dataclass(frozen=True)
class Finding:
    kind: str
    category: str
    start: int
    end: int
    source: str = "rule"  # "rule" | "ner"
    score: float = 1.0

    def value(self, text: str) -> str:
        return text[self.start:self.end]

    def line(self, text: str) -> int:
        return text.count("\n", 0, self.start) + 1


def _entropy(value: str) -> float:
    if not value:
        return 0.0
    counts = Counter(value)
    n = len(value)
    return -sum(c / n * math.log2(c / n) for c in counts.values())


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _valid_card(value: str) -> bool:
    digits = re.sub(r"\D", "", value)
    return 13 <= len(digits) <= 19 and digits[0] in "3456" and len(set(digits)) > 1 and _luhn(digits)


def _valid_assigned(value: str) -> bool:
    if len(value) < 8 or PLACEHOLDER_VALUES.search(value) or not re.search(r"[A-Za-z]", value):
        return False
    # Identifiers, slugs and paths ("settings.API_TOKEN", "got-unblock", "/run/secrets/db")
    # are references, not secrets. Publishable keys (PostHog phc_, Stripe pk_) are public by design.
    if re.fullmatch(r"[A-Za-z_][\w.-]*", value) and not re.search(r"\d", value):
        return False
    if PUBLIC_KEY_PREFIXES.match(value):
        return False
    if "/" in value and not re.search(r"[A-Za-z0-9+/]{20,}={0,2}$", value):
        return False
    return _entropy(value) >= 3.0


def _valid_email(value: str) -> bool:
    return not EXAMPLE_EMAIL_DOMAINS.search(value)


def _not_example(value: str) -> bool:
    return "EXAMPLE" not in value


@dataclass(frozen=True)
class Rule:
    kind: str
    category: str
    pattern: re.Pattern
    group: int = 0
    validate: Optional[Callable[[str], bool]] = None


def _rx(pattern: str, flags: int = 0) -> re.Pattern:
    return re.compile(pattern, flags)


# Order matters only for ties on the same span: specific rules first.
RULES: list[Rule] = [
    Rule("private_key", SECRET, _rx(
        r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----[\s\S]*?"
        r"(?:-----END (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----|\Z)"
    )),
    # A key whose BEGIN line was cut off (`tail key.pem`, a sampled summary): base64 lines then END.
    Rule("private_key", SECRET, _rx(
        r"(?m)(?:^[ \t]*[A-Za-z0-9+/=]{40,}[ \t]*\r?\n){2,}[ \t]*-----END (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"
    )),
    Rule("aws_access_key", SECRET, _rx(r"\b(?:AKIA|ASIA|AGPA|AIDA|AROA)[0-9A-Z]{16}\b"), validate=_not_example),
    Rule("github_token", SECRET, _rx(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,})\b")),
    Rule("slack_token", SECRET, _rx(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    Rule("stripe_key", SECRET, _rx(r"\b(?:sk|rk)_live_[A-Za-z0-9]{16,}\b")),
    Rule("anthropic_key", SECRET, _rx(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    Rule("openai_key", SECRET, _rx(r"\bsk-(?!ant-)(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}")),
    Rule("google_api_key", SECRET, _rx(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    Rule("jwt", SECRET, _rx(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    Rule("bearer_token", SECRET, _rx(r"(?i)\bbearer\s+([A-Za-z0-9._~+/-]{20,}=*)"), group=1,
         validate=lambda v: not PLACEHOLDER_VALUES.search(v)),
    Rule("url_credentials", SECRET, _rx(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s/:@]+:([^\s/@]+)@"), group=1,
         validate=lambda v: not PLACEHOLDER_VALUES.search(v)),
    # 16 digits in fours, Amex 4-6-5, or 13-19 digits unbroken; never part of a decimal or longer number.
    Rule("credit_card", PII, _rx(
        r"(?<![\w.-])(?:\d{4}([ -]?)\d{4}\1\d{4}\1\d{4}|3[47]\d{2}([ -]?)\d{6}\2\d{5}|\d{13,19})(?![\w-]|\.\d)"
    ), validate=_valid_card),
    Rule("ssn", PII, _rx(r"(?<![\w.-])(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}(?![\w-]|\.\d)")),
    # A date only counts as a birth date next to a keyword; bare dates fill every log.
    Rule("date_of_birth", PII, _rx(
        r"(?i)\b(?:dob|d\.o\.b\.?|date[ _-]?of[ _-]?birth|birth[ _-]?date|birthday|born(?:\s+on)?)"
        r"[\"']?\s*[:=]?\s*[\"']?"
        r"(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}|"
        r"\d{1,2}(?:st|nd|rd|th)?\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?,?\s+\d{4}|"
        r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4})"
    ), group=1),
    Rule("email", PII, _rx(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), validate=_valid_email),
    Rule("phone", PII, _rx(
        r"(?<![\w+])(?:\+\d{1,3}[\s.-])?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?!\w)"
    )),
    Rule("assigned_secret", SECRET, _rx(
        r"(?i)\b[\w.-]*(?:secret|token|passw(?:or)?d|passwd|pwd|api[_-]?key|access[_-]?key|"
        r"private[_-]?key|client[_-]?secret)(?:[_-]?(?:key|base|value))*s?[\"']?\s*(?::=|=|:)\s*"
        r"(?:\"([^\"\n]{8,200})\"|'([^'\n]{8,200})'|([^\s\"'`#,;]{8,}))"
    ), group=-1, validate=_valid_assigned),
]

RULE_KINDS = {rule.kind for rule in RULES}
ALL_KINDS = sorted(RULE_KINDS | NER_KINDS)


def settings(config: Optional[dict[str, Any]]) -> dict[str, Any]:
    return dict((config or {}).get("privacy_guard") or {})


def enabled_kinds(settings_: dict[str, Any]) -> set[str]:
    kinds = settings_.get("kinds")
    if kinds is None:
        kinds = DEFAULT_KINDS
    return {str(k) for k in kinds}


def _allow_patterns(settings_: dict[str, Any]) -> list[re.Pattern]:
    compiled = []
    for pattern in settings_.get("allow_patterns") or []:
        try:
            compiled.append(re.compile(str(pattern)))
        except re.error:
            continue
    return compiled


def _rule_findings(text: str, kinds: set[str]) -> Iterable[tuple[int, Finding]]:
    for priority, rule in enumerate(RULES):
        if rule.kind not in kinds:
            continue
        for match in rule.pattern.finditer(text):
            group = rule.group
            if group < 0:
                group = next(i for i in range(1, len(match.groups()) + 1) if match.group(i) is not None)
            start, end = match.span(group)
            value = text[start:end]
            if rule.validate and not rule.validate(value):
                continue
            yield priority, Finding(rule.kind, rule.category, start, end)


def _ner_findings(text: str, kinds: set[str], settings_: dict[str, Any]) -> Iterable[tuple[int, Finding]]:
    wanted = kinds & NER_KINDS
    if not wanted or not settings_.get("ner_enabled"):
        return []
    limit = int(settings_.get("ner_max_chars") or 20_000)
    min_score = float(settings_.get("ner_min_score") or 0.50)
    try:
        from guardians_of_the_token import ner

        entities = ner.detect(text[:limit])
    except Exception:
        return []  # model missing or broken: rules only
    return [
        (len(RULES), Finding(kind, PII, start, end, source="ner", score=score))
        for kind, start, end, score in entities
        if kind in wanted and score >= min_score
    ]


def scan(text: str, config: Optional[dict[str, Any]] = None) -> list[Finding]:
    """Return non-overlapping findings in ``text``, in order."""
    if not text:
        return []
    settings_ = settings(config)
    kinds = enabled_kinds(settings_)
    allow = _allow_patterns(settings_)
    candidates = [*_rule_findings(text, kinds), *_ner_findings(text, kinds, settings_)]
    # Earliest first; on the same start secrets beat PII, then the longest, then the most specific rule.
    candidates.sort(key=lambda pf: (pf[1].start, pf[1].category != SECRET, -(pf[1].end - pf[1].start), pf[0]))
    kept: list[Finding] = []
    last_end = -1
    for _, finding in candidates:
        if finding.start < last_end:
            continue
        value = finding.value(text)
        if any(p.search(value) for p in allow):
            continue
        kept.append(finding)
        last_end = finding.end
    return kept


def placeholder(kind: str, n: int) -> str:
    return f"[GOT_REDACTED:{kind}#{n}]"


def redact(text: str, findings: list[Finding]) -> tuple[str, dict[str, str]]:
    """Replace each finding with a placeholder. The same value gets the same placeholder.

    Returns the redacted text and ``{placeholder: original}``. The mapping is
    for a caller that restores values locally (the proxy); never log it.
    """
    if not findings:
        return text, {}
    by_value: dict[tuple[str, str], str] = {}
    counters: Counter = Counter()
    mapping: dict[str, str] = {}
    parts = []
    pos = 0
    for f in sorted(findings, key=lambda f: f.start):
        value = f.value(text)
        key = (f.kind, value)
        if key not in by_value:
            counters[f.kind] += 1
            by_value[key] = placeholder(f.kind, counters[f.kind])
            mapping[by_value[key]] = value
        parts.append(text[pos:f.start])
        parts.append(by_value[key])
        pos = f.end
    parts.append(text[pos:])
    return "".join(parts), mapping


def restore(text: str, mapping: dict[str, str]) -> str:
    for token, value in mapping.items():
        text = text.replace(token, value)
    return text


def counts(findings: list[Finding]) -> dict[str, int]:
    return dict(Counter(f.kind for f in findings))


def summarize(findings: list[Finding], text: str, limit: int = 6) -> str:
    """Human summary without the values: 'aws_access_key (line 3), email x2 (lines 7, 9)'."""
    lines: dict[str, list[int]] = {}
    for f in findings:
        lines.setdefault(f.kind, []).append(f.line(text))
    parts = []
    for kind, nums in list(lines.items())[:limit]:
        shown = ", ".join(str(n) for n in nums[:3]) + ("…" if len(nums) > 3 else "")
        times = f" x{len(nums)}" if len(nums) > 1 else ""
        label = "lines" if len(nums) > 1 else "line"
        parts.append(f"{kind}{times} ({label} {shown})")
    if len(lines) > limit:
        parts.append(f"+{len(lines) - limit} more kinds")
    return ", ".join(parts)


def mask(value: str) -> str:
    """Short, safe preview for local CLI output only."""
    value = value.replace("\n", " ")
    keep = 4 if len(value) > 12 else 1
    return value[:keep] + "…" + f"({len(value)} chars)"


def value_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]


def is_binary(head: bytes) -> bool:
    return b"\x00" in head


def read_text_for_scan(path: str, max_bytes: int) -> Optional[str]:
    """File text for scanning, or None for binaries and unreadable files."""
    try:
        with open(path, "rb") as fh:
            data = fh.read(max_bytes)
    except OSError:
        return None
    if is_binary(data[:8192]):
        return None
    return data.decode("utf-8", "replace")
