"""Context-specific primitives for rendering untrusted values in Markdown.

Repository-owned renderers must keep their structural Markdown in source code
and pass provider/user-controlled field values through the primitive matching
the destination context.  This module deliberately does not accept a complete
Markdown document and try to sanitize it after interpolation.

Results are read by agents that quote and grep them, so a primitive changes
only the characters that could start active content or a new block in its
context: HTML tags, links, images, code spans, line-start block markers and
script URLs. ``(p < 0.05)``, ``[Title in French].`` or ``IL_6*`` stay as written.
"""

from __future__ import annotations

import html
import re
import unicodedata
from urllib.parse import quote, urlsplit

_ACTIVE_INLINE_RE = re.compile(
    r"""
    (?P<backslash>\\(?=[!-/:-@\[-`{-~]|$))       # would escape the next character, or ours
    | (?P<code>`)
    | (?P<tag><(?=[A-Za-z/!?]|$))                # tag, comment, declaration, autolink
    | (?P<image>!(?=\[))
    | (?P<link>\](?=[(\[]))                      # [label](url), [label][reference]
    | (?P<wikilink>\[(?=\[))
    | (?P<scheme>\b(?:javascript|vbscript|data(?=:[\w.+-]*[/;,])):)
    """,
    re.IGNORECASE | re.VERBOSE,
)
_BLOCK_MARKER_RE = re.compile(
    r"""
    \#{1,6}(?=\s|$)                              # heading
    | >                                          # quote
    | [-+*](?=\s|$)                              # bullet
    | (?P<number>\d{1,9})(?=[.)](?:\s|$))        # ordered item
    | ~{3}                                       # fence
    | =+$                                        # setext underline
    | (?=(?:[-*_]\s*){3,}$)                      # rule, front matter
    | (?=[|:\s]*-[|:\s-]*$)                      # table delimiter row, setext underline
    """,
    re.VERBOSE,
)
# "[label]: url", or the last line of a label that opened on an earlier line.
_LINK_DEFINITION_RE = re.compile(r"^(\[.*?|[^\[]*?)\]:")
_ENTITY_RE = re.compile(r"&(?:#\w{1,8}|[A-Za-z]\w{1,30});")
_LANGUAGE_RE = re.compile(r"[^A-Za-z0-9_+.-]")
_BACKTICK_RUN_RE = re.compile(r"`+")
_RELATIVE_URL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*\Z")


def _string(value: object) -> str:
    return "" if value is None else str(value)


def _is_control(character: str) -> bool:
    return unicodedata.category(character) in {"Cc", "Cf"}


def _without_controls(value: object, *, preserve_newlines: bool) -> str:
    """Remove invisible controls while normalizing whitespace deterministically."""
    raw = _string(value).replace("\r\n", "\n").replace("\r", "\n")
    cleaned: list[str] = []
    for character in raw:
        if character == "\n":
            cleaned.append("\n" if preserve_newlines else " ")
        elif character == "\t":
            cleaned.append(" ")
        elif _is_control(character):
            continue
        elif character.isspace():
            cleaned.append(" ")
        else:
            cleaned.append(character)
    return "".join(cleaned)


def _without_control_entities(text: str) -> str:
    """Drop entities that a renderer would decode to an invisible control."""
    return _ENTITY_RE.sub(
        lambda match: "" if all(map(_is_control, html.unescape(match.group()))) else match.group(),
        text,
    )


def _escape_active(match: re.Match[str]) -> str:
    text = match.group()
    if match.lastgroup == "tag":
        return "&lt;"
    if match.lastgroup == "scheme":
        return f"{text[:-1]}\\:"
    # A link breaks between its brackets; the bracket itself needs no escape.
    return f"{text}\\" if match.lastgroup in {"image", "link", "wikilink"} else f"\\{text}"


def escape_markdown_inline(value: object) -> str:
    """Render an untrusted value inertly after a label on the same line."""
    text = _without_control_entities(_without_controls(value, preserve_newlines=False))
    return _ACTIVE_INLINE_RE.sub(_escape_active, re.sub(r"\s+", " ", text).strip())


def escape_markdown_text(value: object) -> str:
    """Render an untrusted value as one inert Markdown line."""
    escaped = _LINK_DEFINITION_RE.sub(r"\1]\\:", escape_markdown_inline(value))
    marker = _BLOCK_MARKER_RE.match(escaped)
    if marker is None:
        return escaped
    # "1. text" is escaped before its punctuation, every other marker before itself.
    position = len(marker["number"] or "")
    return f"{escaped[:position]}\\{escaped[position:]}"


def escape_markdown_table_cell(value: object) -> str:
    """Render an untrusted value as one inert cell of a Markdown table row."""
    return escape_markdown_inline(value).replace("|", "\\|")


def escape_markdown_block(value: object) -> str:
    """Preserve plain-text paragraphs while preventing Markdown block injection."""
    lines = _without_controls(value, preserve_newlines=True).split("\n")
    return "\n".join(map(escape_markdown_text, lines)).strip()


def escape_markdown_code(value: object) -> str:
    """Render an untrusted value inside a single-backtick code span."""
    text = re.sub(r"\s+", " ", _without_controls(value, preserve_newlines=False)).strip()
    return text.replace("`", "ˋ")


def safe_markdown_url(value: object) -> str | None:
    """Return an encoded HTTP(S) link destination or reject the value."""
    raw = _string(value).strip()
    if not raw or any(character.isspace() or _is_control(character) for character in raw):
        return None
    try:
        parsed = urlsplit(raw)
        hostname = parsed.hostname
        _port = parsed.port
    except (TypeError, ValueError):
        return None
    if parsed.scheme.lower() not in {"http", "https"} or not hostname:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    return quote(raw, safe=":/?&=#%+@;,$~-._")


def _escape_label(value: object) -> str:
    """Link labels carry brackets as entities: any other form could close the label early."""
    return escape_markdown_text(_string(value).replace("[", "&#91;").replace("]", "&#93;"))


def markdown_link(label: object, url: object) -> str:
    """Render an intentional link, falling back to inert label text if unsafe."""
    safe_url = safe_markdown_url(url)
    return f"[{_escape_label(label)}]({safe_url})" if safe_url else escape_markdown_text(label)


def markdown_relative_link(label: object, path: object) -> str:
    """Render a link to a repository-generated relative path."""
    raw_path = _string(path).strip()
    if not _RELATIVE_URL_RE.fullmatch(raw_path) or raw_path.startswith(("/", ".")) or ".." in raw_path.split("/"):
        return escape_markdown_text(label)
    return f"[{_escape_label(label)}]({quote(raw_path, safe='/._-')})"


def markdown_code_block(value: object, *, language: str = "") -> str:
    """Render inert fenced code while allowing arbitrary backticks in content."""
    content = _without_controls(value, preserve_newlines=True)
    longest_run = max((len(match.group(0)) for match in _BACKTICK_RUN_RE.finditer(content)), default=0)
    fence = "`" * max(3, longest_run + 1)
    safe_language = _LANGUAGE_RE.sub("", language)[:32]
    return f"{fence}{safe_language}\n{content}\n{fence}"


def markdown_indented_code_block(value: object) -> str:
    """Render inert indented code, preserving the existing line-oriented layout."""
    content = _without_controls(value, preserve_newlines=True)
    return "\n".join(f"    {line}" for line in content.split("\n"))


def escape_markdown_wikilink_label(value: object) -> str:
    """Render a Foam wikilink label without allowing ``]]`` or ``|`` escape."""
    return _escape_label(value).replace("|", "&#124;")


__all__ = [
    "escape_markdown_block",
    "escape_markdown_code",
    "escape_markdown_inline",
    "escape_markdown_table_cell",
    "escape_markdown_text",
    "escape_markdown_wikilink_label",
    "markdown_code_block",
    "markdown_indented_code_block",
    "markdown_link",
    "markdown_relative_link",
    "safe_markdown_url",
]
