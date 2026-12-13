"""Natural-language constraint assistant.

    "Dr. Meera is not available on Day B 1st shift"
    "Prof Rao busy Monday 2nd shift periods 1-2"

Two interchangeable parsers:
  1. LLM (optional): a local Ollama model returns strict JSON, which we VALIDATE.
  2. Rules: regex/keyword parser. Deterministic, zero dependencies, always available.

The LLM never touches the database. It only proposes JSON; validation decides whether
the proposal is acceptable, otherwise we silently fall back to rules.
"""
from __future__ import annotations

import difflib
import json
import re
import urllib.request
from dataclasses import dataclass

DAY_WORDS = {
    "mon": 0, "monday": 0, "tue": 1, "tues": 1, "tuesday": 1, "wed": 2, "wednesday": 2,
    "thu": 3, "thur": 3, "thurs": 3, "thursday": 3, "fri": 4, "friday": 4,
    "sat": 5, "saturday": 5,
}
TITLES = {"dr", "prof", "professor", "mr", "mrs", "ms", "sir", "madam", "rev"}


@dataclass
class Proposal:
    faculty_id: int
    days: list
    periods: list          # 0-based global period indexes
    source: str            # "llm" | "rules"


# ----------------------------------------------------------------- rules ----
def _tokens(name: str):
    return [t for t in re.findall(r"[a-z]+", name.lower()) if t not in TITLES and len(t) > 2]


def _match_faculty(text: str, faculty):
    words = set(re.findall(r"[a-z]+", text.lower()))
    scored = [(sum(t in words for t in _tokens(name)), fid) for fid, name in faculty]
    scored = [s for s in scored if s[0] > 0]
    if not scored:
        raise ValueError("I couldn't find a faculty member in that sentence.")
    scored.sort(reverse=True)
    if len(scored) > 1 and scored[0][0] == scored[1][0]:
        raise ValueError("That name matches more than one faculty member - use the full name.")
    return scored[0][1]


def _weekday_names(days) -> bool:
    """True when the college names its days Mon, Tue... (so 'Monday' / 'Tue' can be understood)."""
    return bool(days) and days[0].strip().lower()[:3] == "mon"


def _day_index(word: str, days):
    """'monday' / 'Day B' -> position in the college's day list, or None."""
    w = word.strip().lower()
    for i, name in enumerate(days):
        if w == name.strip().lower():
            return i
    if _weekday_names(days) and w in DAY_WORDS and DAY_WORDS[w] < len(days):
        return DAY_WORDS[w]
    return None


def _parse_days(text: str, days):
    """`days` = the college's day names, e.g. ['Day A', ..., 'Day F'] or ['Mon', ..., 'Sat']."""
    low = text.lower()
    if re.search(r"\b(every day|all days|daily|weekdays)\b", low):
        return list(range(len(days)))
    found = set()
    for i, name in enumerate(days):               # the college's own names ("day b")
        if re.search(rf"(?<![a-z]){re.escape(name.strip().lower())}(?![a-z])", low):
            found.add(i)
    if _weekday_names(days):                      # plus Monday / Tue style words
        found |= {i for w, i in DAY_WORDS.items() if re.search(rf"\b{w}\b", low) and i < len(days)}
    if not found:
        raise ValueError(f"Mention at least one day (e.g. {', '.join(days[:3])}).")
    return sorted(found)


def _parse_shifts(text: str, n_shifts: int):
    """Which shifts the sentence names. Nothing named -> every shift."""
    low = text.lower()
    found = set()
    if re.search(r"\b(1st|first|shift\s*1|shift\s*i)\b", low) or re.search(r"\bmorning\b", low):
        found.add(0)
    if re.search(r"\b(2nd|second|shift\s*2|shift\s*ii)\b", low) or re.search(r"\b(afternoon|evening)\b", low):
        found.add(1)
    found = {i for i in found if i < n_shifts}
    return sorted(found) or list(range(n_shifts))


def _parse_local_periods(text: str, per_shift: int):
    """Shift-local period numbers (0-based) or the whole shift."""
    low = re.sub(r"\b(1st|2nd|first|second)\s+shift\b|\bshift\s*[12]\b", " ", text.lower())
    m = re.search(r"\bperiods?\s*(\d+)\s*(?:-|to|–)\s*(?:p|period)?\s*(\d+)", low)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        return list(range(max(a, 1) - 1, min(b, per_shift)))
    m = re.search(r"\b(?:periods?|p)\s*(\d+)\b", low)
    if m and 1 <= int(m.group(1)) <= per_shift:
        return [int(m.group(1)) - 1]
    return list(range(per_shift))


def parse_rules(text, faculty, cfg) -> Proposal:
    shifts = _parse_shifts(text, cfg.N_SHIFTS)
    local = _parse_local_periods(text, cfg.PER_SHIFT)
    return Proposal(
        _match_faculty(text, faculty),
        _parse_days(text, cfg.DAYS),
        [sh * cfg.PER_SHIFT + p for sh in shifts for p in local],
        "rules",
    )


# ------------------------------------------------------------------- LLM ----
def parse_llm(text, faculty, cfg) -> Proposal:
    names = [n for _, n in faculty]
    system = (
        "Convert a college scheduling instruction into JSON with keys: "
        '"faculty" (exactly one of the provided names), '
        '"days" (list of day names, exactly as in: ' + json.dumps(cfg.DAYS) + "), "
        '"shifts" (list of 1 and/or 2; empty list means both shifts), '
        '"periods" (list of integers 1-5 inside the shift; empty list means the whole shift). '
        "Reply with JSON only. Faculty names: " + json.dumps(names)
    )
    body = json.dumps({
        "model": cfg.OLLAMA_MODEL, "stream": False, "format": "json",
        "options": {"temperature": 0},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": text}],
    }).encode()
    req = urllib.request.Request(f"{cfg.OLLAMA_URL}/api/chat", body,
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(json.loads(resp.read())["message"]["content"])

    # --- validate everything the model said ---
    match = difflib.get_close_matches(str(data.get("faculty", "")), names, n=1, cutoff=0.6)
    if not match:
        raise ValueError("LLM returned unknown faculty")
    fid = next(i for i, n in faculty if n == match[0])
    days = sorted({i for i in (_day_index(str(d), cfg.DAYS) for d in data.get("days", []))
                   if i is not None})
    if not days:
        raise ValueError("LLM returned no valid days")
    per = cfg.PER_SHIFT
    shifts = sorted({int(x) - 1 for x in data.get("shifts", []) if 1 <= int(x) <= cfg.N_SHIFTS}) \
        or list(range(cfg.N_SHIFTS))
    local = sorted({int(p) - 1 for p in data.get("periods", []) if 1 <= int(p) <= per}) or list(range(per))
    periods = [sh * per + p for sh in shifts for p in local]
    return Proposal(fid, days, periods, "llm")


# ----------------------------------------------------------------- entry ----
def interpret(text: str, faculty, cfg) -> Proposal:
    """`faculty` is a list of (id, name). Raises ValueError with a user-facing message."""
    text = (text or "").strip()
    if not text:
        raise ValueError("Type an instruction first.")
    if cfg.USE_LLM:
        try:
            return parse_llm(text, faculty, cfg)
        except Exception:      # network, JSON, validation... fall back, never fail the user
            pass
    return parse_rules(text, faculty, cfg)