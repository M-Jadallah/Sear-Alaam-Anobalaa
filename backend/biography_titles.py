"""Search labels for wrapped and incomplete OpenITI headings."""
import re

from .normalization import normalize_arabic

_PART = re.compile(r"(?m)^(?:###[ \t]*[$]{1,2}[ \t]*|~~[ \t]*)")
_CONTINUATION = re.compile(r"(?:\r?\n~~[^\r\n]*)*")
_NUMBER_ONLY = re.compile(r"\s*\d+\s*[-–—]?\s*")
_LABEL = re.compile(r"#[ \t]+[-–—]?[ \t]*(?P<body>[^\r\n]+)")
_NARRATION = re.compile(r"^(?:[وف])?(?:قال(?:ت|وا)?|قلت|حدث(?:نا|ني)|اخبر(?:نا|ني)|سمعت|ذكر|روي)\b")
_TECHNICAL = re.compile(r"PageV[0-9]+P[0-9]+|(?<!\w)ms[0-9]+(?!\w)|</span>")


def _label(value):
    return " ".join(_TECHNICAL.sub(" ", _PART.sub("", value)).split())


def title_projection(bio):
    text, offset, heading = bio["full_text"], bio["source_char_start"], bio["heading"]
    stop = text.find("\n")
    if stop < 0:
        return _label(heading), None
    first_end = stop - int(text[stop - 1] == "\r")
    extension = _CONTINUATION.match(text, first_end)
    if _NUMBER_ONLY.fullmatch(heading):
        candidate = _LABEL.match(text, stop + 1)
        if candidate is None:
            return _label(heading), None
        end = _CONTINUATION.match(text, candidate.end()).end()
        start = candidate.start("body")
        body = text[start:end]
        # Suggest only title-like fragments carrying the edition's marks, or an
        # explicitly detached title after a dash. Never create an identity.
        if len(body) > 180 or not ("*" in body or "PageV" in body or candidate[0].lstrip("# ").startswith(("-", "–", "—"))):
            return _label(heading), None
        label = _label(body)
        if len(label) > 240 or not any(char.isalpha() for char in label) or _NARRATION.match(normalize_arabic(label)):
            return _label(heading), None
        return _label(heading) + " " + label, (label, "candidate", offset + start, offset + end)
    if extension.end() > first_end:
        label = _label(text[:extension.end()])
        if normalize_arabic(label) != normalize_arabic(_label(heading)):
            return label, (label, "continuation", offset, offset + extension.end())
    return _label(heading), None


def index_titles(db, source_id):
    rows = db.execute("SELECT id,heading,full_text,source_char_start FROM biographies WHERE source_id=? ORDER BY id", (source_id,))
    for row in rows:
        label, special = title_projection(row)
        normalized = normalize_arabic(label)
        db.execute("INSERT INTO biography_titles_fts(rowid,normalized_heading) VALUES (?,?)", (row["id"], normalized))
        if special:
            db.execute("""INSERT INTO biography_title_annotations(
                biography_id,label,kind,source_char_start,source_char_end,normalized_heading
            ) VALUES (?,?,?,?,?,?)""", (row["id"], *special, normalized))
