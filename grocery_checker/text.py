from __future__ import annotations

import re

_PUNCT = re.compile(r"[\"'׳״`.,;:()\[\]{}\-_/\\*+!?]")


# geresh/gershayim inside a word: ג'ינג'ר = גינגר, צ'יפס = ציפס, בד"צ = בדצ, מ"ל = מל
_GERESH = re.compile(r"(?<=[\u05d0-\u05ea])['׳`\"״](?=[\u05d0-\u05ea])")


def normalize(s: str) -> str:
    s = _PUNCT.sub(" ", _GERESH.sub("", s.lower()))
    s = re.sub(r"(\d)\s*%", r"\1%", s)
    return " ".join(s.split())


def tokens(s: str) -> list[str]:
    return normalize(s).split()


def stem(tok: str) -> str:
    """Very light Hebrew plural/singular folding: עגבניות/עגבניה -> עגבני, ביצים -> ביצ."""
    if len(tok) >= 5 and tok.endswith(("ות", "ים")):
        return tok[:-2]
    if len(tok) >= 4 and tok.endswith("ה"):
        return tok[:-1]
    return tok
