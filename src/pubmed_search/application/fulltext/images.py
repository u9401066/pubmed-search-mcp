"""The image files of an article's figures, for a reader who keeps the text in a directory."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlsplit

from pubmed_search.shared.exceptions import PublicRequestError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from .sections import FulltextSection

#: One article gives no more than this; the address of every image stays in the text.
MAX_ARTICLE_IMAGE_BYTES = 60_000_000
_UNSAFE_RE = re.compile(r"[^\w.-]+")


@dataclass
class SavedImages:
    """The figures with the names of their files, the files, and why a file is not there."""

    sections: list[FulltextSection]
    files: dict[str, bytes] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    on_page: list[str] = field(default_factory=list)
    """Figures whose image can still be found on the page of the article, which is read for one article only."""


async def read_images(
    sections: Sequence[FulltextSection],
    prefix: str,
    read: Callable[[str, int], Awaitable[bytes]],
    *,
    page_asked: bool = True,
) -> SavedImages:
    """Read the images whose addresses stand below the figures among *sections*, one after the other.

    Args:
        sections: What is printed of the article.
        prefix: Begins every file name, so that the files of one article stay together.
        read: Gives the file at an address, or fails when it is longer than the bytes that are left.
        page_asked: Whether the page of the article was searched for the addresses.
    """
    saved = SavedImages(list(sections))
    left = MAX_ARTICLE_IMAGE_BYTES
    for position, section in enumerate(sections):
        lines = section.content.split("\n")
        for number, line in enumerate(lines):
            url = line.removeprefix("Image: ")
            if section.images is None or url not in section.images:
                continue
            name = f"{prefix}_{_UNSAFE_RE.sub('_', PurePosixPath(unquote(urlsplit(url).path)).name)}"
            if name not in saved.files:
                try:
                    saved.files[name] = await read(url, left)
                except PublicRequestError as exc:
                    saved.problems.append(f"image of {section.path[-1]} not saved: {exc}; it is at {url}")
                    continue
                left -= len(saved.files[name])
            lines[number] = f"Image: {name} ({url})"
        saved.sections[position] = replace(section, content="\n".join(lines))
    without: list[str] = []
    for section in sections:
        if section.images is None or (section.images and all(url.startswith("http") for url in section.images)):
            continue
        (saved.on_page if section.images and not page_asked else without).append(section.path[-1])
    if without:
        saved.problems.append(f"no image address for {', '.join(without)}; its text says where to look")
    return saved


__all__ = ["MAX_ARTICLE_IMAGE_BYTES", "SavedImages", "read_images"]
