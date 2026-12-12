"""Cleans each page's HTML before the llmstxt plugin turns it into Markdown.

Cross-references in the API reference carry the target's rendered heading,
HTML included, as their ``title``; in Markdown that becomes a link title full
of markup, so link titles are dropped.
"""

from __future__ import annotations

import re


LINK_TITLE = re.compile(r'(<a\b[^>]*?)\s+title="[^"]*"')


def preprocess(html: str, output: str) -> str:  # noqa: ARG001 (the plugin's signature)
    """Return the page's HTML without link titles."""
    return LINK_TITLE.sub(r"\1", html)
