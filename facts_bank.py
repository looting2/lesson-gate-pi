"""Multiplication facts for the Times Tables mission (Common Core Grade 3: 3.OA.C.7, fluently multiply within 100).

Pure data: no web or database code. Lesson Gate adds all 100 facts (1 x 1 to 10 x 10) once, as approved typed-answer
questions. The usual spaced review does the rest: a fact he misses comes back the next day, and facts he knows come
round less and less often. fact_of() reads a fact back from a question, for the mastery grid.
"""
import re

STANDARD = "3.OA.C.7 Multiply within 100 fluently (times tables)"
SIZE = 10

COUNT_HINTS = {
    1: "Any number times 1 stays the same.",
    2: "Times 2 is a double: add the number to itself.",
    5: "Count by 5s. The answer ends in 5 or 0.",
    9: "Times 9: work out times 10, then take one group away.",
    10: "Times 10: put a 0 on the end.",
}


def skip_count(n: int, times: int) -> str:
    return ", ".join(str(n * k) for k in range(1, min(times, 4) + 1)) + ("..." if times > 4 else "")


def questions() -> list:
    out = []
    for a in range(1, SIZE + 1):
        for b in range(1, SIZE + 1):
            small, big = sorted((a, b))
            hint = COUNT_HINTS.get(small) or COUNT_HINTS.get(big) or \
                f"Count by {big}s, {small} times: {skip_count(big, small)}"
            out.append({"qtype": "entry", "prompt": f"{a} × {b} = ?", "answer": str(a * b), "standard": STANDARD,
                        "hint": hint, "explanation": f"{a} groups of {b} make {a * b}."})
    return out


FACT_RE = re.compile(r"^\s*(\d{1,2})\s*[×x*]\s*(\d{1,2})\s*=\s*\?\s*$")


def fact_of(prompt: str):
    """(a, b) for a times-table question like '7 × 8 = ?', or None."""
    match = FACT_RE.match(prompt or "")
    if not match:
        return None
    a, b = int(match.group(1)), int(match.group(2))
    return (a, b) if 1 <= a <= SIZE and 1 <= b <= SIZE else None
