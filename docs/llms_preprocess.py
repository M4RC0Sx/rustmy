"""Cleans each page's HTML before the llmstxt plugin turns it into Markdown.

Cross-references in the API reference carry the target's rendered heading,
HTML included, as their ``title``; in Markdown that becomes a link title full
of markup, so link titles are dropped.

Content tabs keep their labels in a list of their own, which the conversion
drops, leaving the tabs one after another with nothing to tell them apart; so
each label is repeated in bold right above its tab's content.

Only the Markdown copies and ``llms-full.txt`` see these changes, never the
published HTML.
"""

from __future__ import annotations

import re

from html.parser import HTMLParser


LINK_TITLE = re.compile(r'(<a\b[^>]*?)\s+title="[^"]*"')


class TabLabels(HTMLParser):
    """Finds where each content tab starts, and the label it belongs to."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.found: list[tuple[int, str]] = []
        self._html = html
        self._lines = [0, *(match.end() for match in re.finditer("\n", html))]
        # One entry per open <div>: a tab set's labels still to place, or None
        # for any other. The innermost set is the one a tab belongs to.
        self._divs: list[list[str] | None] = []
        self._label_start = 0
        self.feed(html)
        self.close()

    def _tag_start(self) -> int:
        line, column = self.getpos()
        return self._lines[line - 1] + column

    def _tag_end(self) -> int:
        return self._tag_start() + len(self.get_starttag_text() or "")

    def _tab_set(self) -> list[str] | None:
        return next(
            (labels for labels in reversed(self._divs) if labels is not None), None
        )

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "label":
            self._label_start = self._tag_end()
        elif tag == "div":
            classes = (dict(attrs).get("class") or "").split()
            labels = self._tab_set()
            if "tabbed-block" in classes and labels:
                self.found.append((self._tag_end(), labels.pop(0)))
            self._divs.append([] if "tabbed-set" in classes else None)

    def handle_endtag(self, tag: str) -> None:
        if tag == "div" and self._divs:
            self._divs.pop()
        elif tag == "label" and (labels := self._tab_set()) is not None:
            labels.append(self._html[self._label_start : self._tag_start()])


def label_tabs(html: str) -> str:
    """Return the HTML with each tab's label in bold above its content."""
    pieces = []
    done = 0
    for position, label in TabLabels(html).found:
        pieces += [html[done:position], f"<p><strong>{label}</strong></p>"]
        done = position
    return "".join([*pieces, html[done:]])


def preprocess(html: str, output: str) -> str:  # noqa: ARG001 (the plugin's signature)
    """Return the page's HTML without link titles and with its tabs labelled."""
    return label_tabs(LINK_TITLE.sub(r"\1", html))
