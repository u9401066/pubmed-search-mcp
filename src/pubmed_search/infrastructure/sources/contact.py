"""Contact identity helpers for external source clients."""

from __future__ import annotations

from pubmed_search import __version__

#: Where whoever runs a website can read what this client is and write to its authors, as in pyproject.toml.
REPOSITORY_URL = "https://github.com/u9401066/pubmed-search-mcp"

# Built-in defaults that only look like a contact. Providers that require a real
# one refuse them, or must never receive them.
PLACEHOLDER_CONTACTS = frozenset({"pubmed-search@example.com", "pubmed-search-mcp@example.com"})


def _normalize_contact_email(email: str | None) -> str | None:
    if not isinstance(email, str):
        return None
    normalized = email.strip()
    return normalized or None


def get_source_contact_email() -> str | None:
    """Return the contact identity bound to the current source runtime."""
    from .runtime import get_source_runtime

    return get_source_runtime().contact_email


def first_contact_email(*candidates: str | None) -> str | None:
    """Return the first non-empty email from explicit, runtime, or settings candidates."""
    for candidate in candidates:
        normalized = _normalize_contact_email(candidate)
        if normalized:
            return normalized
    return None


def is_configured_contact(email: str | None) -> bool:
    """Whether ``email`` is an operator-configured contact (not empty, not a built-in placeholder)."""
    cleaned = (_normalize_contact_email(email) or "").lower()
    return "@" in cleaned and cleaned not in PLACEHOLDER_CONTACTS


def page_user_agent(email: str | None) -> str:
    """How a reader of one PMC article page names itself: with the operator's address, or else its public repository."""
    if is_configured_contact(email):
        return f"pubmed-search-mcp/1.0 (mailto:{str(email).strip()})"
    return f"pubmed-search-mcp/{__version__} (+{REPOSITORY_URL})"


__all__ = [
    "PLACEHOLDER_CONTACTS",
    "REPOSITORY_URL",
    "first_contact_email",
    "get_source_contact_email",
    "is_configured_contact",
    "page_user_agent",
]
