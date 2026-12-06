"""Deterministic parsing of user messages, used when model output comes back incomplete.

These helpers only fill gaps: a small model can return null slots for a message that
plainly names an event or a new title. Everything they return is treated as data.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_QUOTED = re.compile(
    r"""["“”]([^"“”]+)["“”]"""  # straight or curly double quotes
    r"""|‘([^‘’]+)’"""  # curly single quotes
    r"""|(?<!\w)'([^']+)'(?!\w)"""  # straight single quotes, but not apostrophes
)


def _quoted_text(match: re.Match[str]) -> str:
    return next(group for group in match.groups() if group).strip()


def quoted_phrases(message: str) -> list[str]:
    """Return non-blank quoted phrases in order, including the curly quotes iOS types."""
    phrases = (_quoted_text(match) for match in _QUOTED.finditer(message))
    return [phrase for phrase in phrases if phrase]


@dataclass(frozen=True)
class RenameRequest:
    target: str | None  # None when the message says "it" or names no event
    new_title: str
    quoted: bool  # the new title was explicitly quoted, so it is verbatim


# Placeholders stand in for quoted text so " to " inside a title can't split the match.
_PLACEHOLDER = "\x00{}\x00"
_PLACEHOLDER_RE = re.compile("\x00(\\d+)\x00")

_RENAME_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\b(?:rename|retitle)\s+(?:to|as)\s+(?P<new>.+)$",
        r"\b(?:rename|retitle)\s+(?P<target>.+?)\s+(?:to|as)\s+(?P<new>.+)$",
        r"\b(?:change|update|set|edit)\s+(?:the\s+)?(?:title|name)\s+of\s+"
        r"(?P<target>.+?)\s+to\s+(?P<new>.+)$",
        r"\b(?:change|update|set|edit)\s+(?:(?P<target>.+?)(?:['’]s)?\s+)?"
        r"(?:title|name)\s+to\s+(?P<new>.+)$",
    )
)

_ORDINALS = {"first": 0, "second": 1, "third": 2, "fourth": 3, "fifth": 4, "last": -1}
_REFERENCE_WORDS = frozenset(
    {"a", "an", "the", "my", "it", "its", "this", "that", "one", "event", "entry", *_ORDINALS}
)
_ORDINAL_RE = re.compile(rf"\b({'|'.join(_ORDINALS)})\b(?=\s+(?:one|event)\b|\s*[.!?]*$)", re.I)
# "that" and "this" count only where they stand for an event, not in "the thing that starts".
_POINTER_RE = re.compile(
    r"\b(?:it|its)\b"
    r"|\b(?:this|that)\b(?=\s+(?:one|event|appointment|meeting|to|on|at|for)\b|\s*[.!?]*$)",
    re.IGNORECASE,
)
_WRAPPING_QUOTES = "\"'“”‘’"
# Unlike "meeting" or "appointment", these say nothing about the event, even as a title.
_PLACEHOLDER_WORDS = frozenset(
    {"a", "an", "the", "my", "new", "something", "thing", "event", "entry", "item", "it", "this",
     "that", "one"}
)


def is_reference_only(text: str) -> bool:
    """True for text like "it" or "that event", which names no particular event."""
    words = re.findall(r"[a-z0-9'’-]+", text.lower())
    return all(word in _REFERENCE_WORDS for word in words)


def ordinal_reference(message: str) -> int | None:
    """Return the list index meant by "the second one" or "the last event", if any."""
    match = _ORDINAL_RE.search(message)
    return _ORDINALS[match.group(1).lower()] if match else None


def points_at_something(message: str) -> bool:
    """True if the message uses a word like "it" or "that" that needs an antecedent."""
    return _POINTER_RE.search(message) is not None


def is_placeholder_title(title: str, message: str) -> bool:
    """True for a title like "Something", unless the user explicitly quoted it."""
    if title.strip().lower() in {phrase.lower() for phrase in quoted_phrases(message)}:
        return False
    words = re.findall(r"[a-z0-9'’-]+", title.lower())
    return all(word in _PLACEHOLDER_WORDS for word in words)


def clean_title(title: str) -> str:
    """Remove quotes a model copied along with the title."""
    return title.strip().strip(_WRAPPING_QUOTES).strip()


def parse_rename(message: str) -> RenameRequest | None:
    """Parse an explicit rename such as: Change the title of X to "Y"."""
    # Every quote gets a placeholder, even a blank one, so the indexes always line up.
    phrases: list[str] = []

    def mask(match: re.Match[str]) -> str:
        phrases.append(_quoted_text(match))
        return _PLACEHOLDER.format(len(phrases) - 1)

    masked = _QUOTED.sub(mask, message.strip())

    def restore(text: str) -> str:
        return _PLACEHOLDER_RE.sub(lambda m: phrases[int(m.group(1))], text).strip()

    for pattern in _RENAME_PATTERNS:
        match = pattern.search(masked)
        if match is None:
            continue
        new_masked = match.group("new")
        placeholder = _PLACEHOLDER_RE.search(new_masked)
        if placeholder:
            new_title = phrases[int(placeholder.group(1))]
        else:
            new_title = new_masked.strip().rstrip(".!?,;:").strip()
        if not new_title:
            return None
        groups = match.groupdict()
        target = restore(groups["target"]) if groups.get("target") else None
        if target is not None and is_reference_only(target):
            target = None
        return RenameRequest(target=target, new_title=new_title, quoted=placeholder is not None)
    return None


_MONTHS = (
    "january|february|march|april|may|june|july|august|september|october|november|december"
    "|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec"
)
_WEEKDAYS = "monday|tuesday|wednesday|thursday|friday|saturday|sunday"
_NUMBER_WORDS = "one|two|three|four|five|six|seven|eight|nine|ten|\\d+"

_WHEN_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\b\d{1,2}(?::\d{2})?\s*(?:a\.?m\b\.?|p\.?m\b\.?)",
        r"\bat\s+\d{1,2}(?::\d{2})?\b",
        r"\b(?:noon|midnight|tonight)\b",
        r"\ball[- ]day\b",
        r"\b(?:the\s+)?day after tomorrow\b",
        r"\b(?:later\s+)?(?:today|tomorrow)(?:\s+(?:morning|afternoon|evening|night))?\b",
        rf"\b(?:this|next)\s+(?:{_WEEKDAYS}|week|weekend|month)\b",
        rf"\b(?:{_WEEKDAYS})\b",
        rf"\bin\s+(?:{_NUMBER_WORDS})\s+(?:minutes?|hours?|days?|weeks?|months?)\b",
        r"\b(?:at\s+)?(?:the\s+)?end of (?:the\s+)?month\b",
        rf"\b(?:{_MONTHS})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?\b",
        r"\b\d{4}-\d{2}-\d{2}\b",
        r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b",
    )
)

_CALENDAR_PHRASE = re.compile(r"\b(?:on|to|in|onto)\s+(?:my|the)\s+calendar\b", re.IGNORECASE)
_NAMED = re.compile(r"\b(?:called|titled|named)\s+(.+)$", re.IGNORECASE)
_LEADING_POLITE = re.compile(r"^(?:please|can you|could you|would you|hey|hi|ok|okay)\b\s*", re.I)
_LEADING_VERB = re.compile(
    r"^(?:remind me (?:to|about)|set up|add|create|schedule|book|put|make|plan|new)\b\s*",
    re.IGNORECASE,
)
_LEADING_WORD = re.compile(r"^(?:a|an|the|my|for|on|at)\s+", re.IGNORECASE)
_TRAILING_WORD = re.compile(
    r"\s+(?:at|on|for|from|by|in|to|through|until|till|during|starting|and)$", re.IGNORECASE
)
_LONE_CONNECTOR = re.compile(
    r"^(?:at|on|for|from|by|in|to|through|until|till|during|starting|and)$", re.IGNORECASE
)

# Words that describe an event's type without naming it.
_GENERIC_NAMES = frozenset(
    {
        "appointment",
        "calendar",
        "entry",
        "event",
        "events",
        "item",
        "it",
        "meeting",
        "one",
        "reminder",
        "something",
        "that",
        "thing",
        "this",
    }
)
_MAX_TITLE_WORDS = 12


def recover_title(message: str, expressions: list[str]) -> str | None:
    """Recover an event title from a create request, or None if nothing names the event.

    Quoted text wins verbatim. Otherwise strip the request verb and the date and time
    phrases, including any expressions the model already extracted, and keep what's left.
    """
    phrases = quoted_phrases(message)
    if phrases:
        return phrases[0]

    text = message.strip()
    for expression in expressions:
        tokens = expression.split()
        if tokens:
            flexible = r"\s+".join(re.escape(token) for token in tokens)
            text = re.sub(rf"(?<!\w){flexible}(?!\w)", " ", text, flags=re.IGNORECASE)
    for pattern in _WHEN_PATTERNS:
        text = pattern.sub(" ", text)
    text = _CALENDAR_PHRASE.sub(" ", text)
    text = " ".join(text.split()).strip(" \t.,;:!?-–—")

    named = _NAMED.search(text)
    if named:
        text = named.group(1).strip()

    while (stripped := _LEADING_POLITE.sub("", text)) != text:
        text = stripped
    text = _LEADING_VERB.sub("", text)
    while (stripped := _LEADING_WORD.sub("", text)) != text:
        text = stripped
    while (stripped := _TRAILING_WORD.sub("", text)) != text:
        text = stripped
    text = text.strip(" \t.,;:!?-–—")

    if not text or _LONE_CONNECTOR.match(text):
        return None
    words = text.split()
    if len(words) > _MAX_TITLE_WORDS:
        return None
    if all(word.lower() in _GENERIC_NAMES for word in words):
        return None
    return text


_CLOCK_TIME = re.compile(
    r"\b\d{1,2}(?::\d{2})?\s*[ap]\.?m\b\.?|\b\d{1,2}:\d{2}\b|\bnoon\b|\bmidnight\b",
    re.IGNORECASE,
)


def clock_times(message: str) -> list[str]:
    """Explicit clock times in a message, such as "8am" or "14:30", outside quoted text."""
    unquoted = _QUOTED.sub(" ", message)
    return [match.group(0).strip() for match in _CLOCK_TIME.finditer(unquoted)]
