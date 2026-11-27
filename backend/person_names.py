"""Name-only lookup forms; they never determine identity."""
import re

from .normalization import normalize_arabic

KUNYA_FORMS = {"ابا": "ابو", "ابي": "ابو", "ابو": "ابو"}
COMPOUND_STARTS = {"عبد", "ابو"}
NAME_CONNECTORS = {"بن", "ابن", "بنت"}
_WORD = r"[\u0621-\u064a\u0671][\u0621-\u065f\u0670\u0671]*"
_ATOM = rf"(?:(?:عبد|أبو|أبي|أبا)[ \t]+{_WORD}|{_WORD})"
_CHAIN = re.compile(rf"{_ATOM}(?:[ \t]+(?:بن|ابن|بنت)[ \t]+{_ATOM}){{1,4}}")
_EDITORIAL = re.compile(r"PageV[0-9]+P[0-9]+|(?<!\w)ms[0-9]+(?!\w)|\*+|\(([0-9،\sعخمدتسقحجهكفخت]*)\)")


def display_name(name):
    return " ".join(_EDITORIAL.sub(" ", name).split()).strip(" .،")


def name_token(token):
    return KUNYA_FORMS.get(token, token)


def name_lookup(text):
    return " ".join(name_token(token) for token in normalize_arabic(text).split())


def credible_alias(name, alias):
    """Reject breaks inside a compound; retain separate, ambiguous full names."""
    full = name_lookup(display_name(name)).split()
    parts = name_lookup(display_name(alias)).split()
    if not parts or parts[-1] in COMPOUND_STARTS | NAME_CONNECTORS:
        return False
    width = len(parts)
    return any(
        full[i:i + width] == parts
        and (i == 0 or full[i - 1] not in COMPOUND_STARTS)
        for i in range(len(full) - width + 1)
    )


def aliases_from_name(name):
    label = display_name(name)
    aliases = dict.fromkeys([label, *(match[0] for match in _CHAIN.finditer(label))])
    return [alias for alias in aliases if len(name_lookup(alias).split()) >= 2 and credible_alias(label, alias)]
