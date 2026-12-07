"""Make model-written text safe to put in a Markdown report.

Finding text comes from an LLM that has read an untrusted repo, so it can carry an image
whose URL leaks data when the report is rendered, raw HTML, a `javascript:` link, a
backtick that closes a code span, or a newline that starts a new heading. `text` and
`code` neutralize those; they change how the text renders, not what it says.
"""

from __future__ import annotations

import re

_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069]")


def text(value: object, *, one_line: bool = False) -> str:
    """Plain text for a Markdown paragraph, heading or list item."""
    # CommonMark ends a line at \r too; make every line break \n before anything else.
    s = _CTRL.sub("", str(value).replace("\r\n", "\n").replace("\r", "\n"))
    if one_line:
        s = " ".join(s.split())
    s = s.replace("\\", "\\\\")
    s = s.replace("&", "&amp;")  # so model text cannot write an entity such as &lt; or &#35;
    s = s.replace("<", "&lt;").replace(">", "&gt;")
    for ch in "[]!`*_|":
        s = s.replace(ch, "\\" + ch)
    if not one_line:
        # A line that starts with #, >, -, +, =, a number and . or ), or a fence must not
        # become a heading (also a setext === underline), quote, list or code block.
        s = re.sub(r"(?m)^(\s*)([#+=\-]|\d+[.)]|~{3,})", r"\1\\\2", s)
    return s


def code(value: object) -> str:
    """An inline code span that the content cannot close."""
    s = " ".join(_CTRL.sub("", str(value)).split())
    run = max((len(m) for m in re.findall(r"`+", s)), default=0)
    fence = "`" * (run + 1)
    pad = " " if s.startswith("`") or s.endswith("`") else ""
    return f"{fence}{pad}{s}{pad}{fence}"


def block(value: object) -> list[str]:
    """Lines of a fenced code block, with a fence the content cannot close."""
    s = _CTRL.sub("", str(value)).replace("\r", "")
    run = max((len(m) for m in re.findall(r"`{3,}", s)), default=2)
    fence = "`" * max(3, run + 1)
    return [f"{fence}sh", *s.split("\n"), fence]
