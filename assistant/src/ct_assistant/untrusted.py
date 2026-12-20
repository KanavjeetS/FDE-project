"""Wrapping of untrusted content for the model (PHASE_7_PLAN D6).

Every tool result that carries text written by someone outside the ontology (supplier emails,
attachments, free-text fields) reaches the model only inside one `<untrusted source=".." key="..">`
block. `clean` removes control and invisible direction characters, and neutralises anything inside
the text that would close or open such a block, so the text cannot end its own block early. The
system prompt tells the model that everything inside these blocks is data.

Pure: no database, no network.
"""

from __future__ import annotations

import re
from typing import Final

TAG: Final = "untrusted"
_ATTR: Final = re.compile(r"[A-Za-z0-9._:-]{1,120}")
# C0 and C1 controls except tab and newline; zero-width and bidi marks; byte-order mark.
_CONTROL: Final = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f​-‏‪-‮⁦-⁩﻿]")
_CR: Final = re.compile(r"\r\n?")
# A tag that would open or close an untrusted block, in any case and with spaces.
_BLOCK_TAG: Final = re.compile(r"<(\s*/?\s*)untrusted", re.IGNORECASE)


def clean(text: str) -> str:
    """The text with control and invisible marks removed and block tags neutralised."""
    no_control = _CONTROL.sub("", _CR.sub("\n", text))
    return _BLOCK_TAG.sub(lambda m: "&lt;" + m.group(1) + "untrusted", no_control)


def _attribute(name: str, value: str) -> str:
    if _ATTR.fullmatch(value) is None:
        raise ValueError(f"attribute {name} must be 1 to 120 letters, digits or . _ : -")
    return value


def wrap(source: str, key: str, text: str) -> str:
    """One untrusted block: `source` names the tool, `key` the ontology object or message."""
    src = _attribute("source", source)
    obj = _attribute("key", key)
    return f'<{TAG} source="{src}" key="{obj}">\n{clean(text)}\n</{TAG}>'
