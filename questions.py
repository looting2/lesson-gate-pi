"""Question types, validation and scoring for Lesson Gate rounds.

Pure functions: no database or web code, so every rule here is easy to test.
Stored payloads (they hold the correct answer and never go to the child):
    entry   {"answer": str}
    choice  {"choices": [correct, wrong, wrong, ...]}   (shuffled when served)
    letters {"word": str}                               (tiles shuffled when served)
    order   {"items": [in the correct order]}           (shuffled when served)
    sort    {"groups": [a, b], "items": [[text, 0 or 1], ...]}  (items shuffled when served)
"""
import difflib
import random
import re

SUBJECT_TYPES = {
    "math": ("entry", "choice", "order", "sort"),
    "typing": ("entry",),
    "spelling": ("letters", "entry", "choice"),
    "reading": ("choice", "entry", "order"),
    "science": ("choice", "entry", "order", "sort"),
}
TYPE_LABELS = {
    "entry": "Type the answer",
    "choice": "Multiple choice",
    "letters": "Build the word",
    "order": "Put in order",
    "sort": "Sort into two groups",
}


def _squash(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def edit_distance(a: str, b: str) -> int:
    """Fewest single-character insertions, deletions or changes that turn a into b."""
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb)))
        previous = current
    return previous[-1]


def typing_score(expected: str, submitted: str) -> int:
    """Accuracy 0-100. One missed letter costs one mistake, not every letter after it."""
    expected, submitted = _squash(expected), _squash(submitted)
    return max(0, round((1 - edit_distance(expected, submitted) / max(len(expected), 1)) * 100))


def missed_words(expected: str, submitted: str, limit: int = 5) -> list:
    """Words from the target sentence that were not typed correctly."""
    target, typed = _squash(expected).split(), _squash(submitted).split()
    matched = set()
    for block in difflib.SequenceMatcher(None, target, typed, autojunk=False).get_matching_blocks():
        matched.update(range(block.a, block.a + block.size))
    return [w.rstrip(".,!?;:") or w for i, w in enumerate(target) if i not in matched][:limit]


def _text(value, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _lines(value) -> list:
    """Accept a list or a newline-separated string."""
    if isinstance(value, str):
        value = value.splitlines()
    return [_text(v, 100) for v in (value or []) if _text(v, 100)]


def _unique(values: list) -> list:
    seen, out = set(), []
    for v in values:
        if v.lower() not in seen:
            seen.add(v.lower())
            out.append(v)
    return out


def verify_arithmetic(prompt: str, answer: str) -> str:
    """For prompts like '38 + 25 = ?', return a warning if the answer looks wrong."""
    m = re.fullmatch(
        r"\s*(\d+(?:\.\d+)?)\s*([+\-x×*÷/])\s*(\d+(?:\.\d+)?)\s*=\s*\?*\s*", prompt.replace("−", "-"))
    if not m:
        return ""
    a, op, b = float(m.group(1)), m.group(2), float(m.group(3))
    if op in "÷/" and b == 0:
        return ""
    value = {"+": a + b, "-": a - b}.get(op) if op in "+-" else (a * b if op in "x×*" else a / b)
    try:
        given = float(answer)
    except ValueError:
        return f"Check this answer: {prompt.strip()} works out to {value:g}."
    return "" if abs(given - value) < 1e-9 else f"Check this answer: {prompt.strip()} works out to {value:g}."


def normalize(subject: str, raw: dict):
    """Validate one question from a form or from Claude.

    Returns (qtype, payload, prompt, hint, explanation). Raises ValueError if unusable.
    """
    if subject not in SUBJECT_TYPES:
        raise ValueError("unknown subject")
    qtype = _text(raw.get("qtype") or "entry", 20)
    if qtype not in SUBJECT_TYPES[subject]:
        raise ValueError(f"{qtype} questions are not available for {subject}")
    prompt = _text(raw.get("prompt"), 300)
    if not prompt:
        raise ValueError("a question is required")
    answer = _text(raw.get("answer"), 200)

    if qtype == "entry":
        if subject == "typing":
            answer = prompt
        if not answer:
            raise ValueError("an answer is required")
        payload = {"answer": answer}
    elif qtype == "choice":
        wrong = [w for w in _unique(_lines(raw.get("wrong_choices"))) if w.lower() != answer.lower()]
        if not answer or len(wrong) < 2:
            raise ValueError("a correct answer and at least two different wrong choices are required")
        payload = {"choices": [answer] + wrong[:4]}
    elif qtype == "letters":
        word = answer.lower()
        if not re.fullmatch(r"[a-z]{2,15}", word):
            raise ValueError("the word must be 2 to 15 letters")
        payload = {"word": word}
    elif qtype == "sort":
        groups = [_text(g, 40) for g in (raw.get("groups") or [raw.get("group_a"), raw.get("group_b")])]
        if len(groups) != 2 or not all(groups) or groups[0].lower() == groups[1].lower():
            raise ValueError("a sort question needs two different group names")
        pairs = []
        for entry in raw.get("sort_items") or []:  # from Claude: [{"text", "group"}]
            if isinstance(entry, dict) and str(entry.get("group")) in ("0", "1"):
                pairs.append([_text(entry.get("text"), 60), int(entry["group"])])
        if not pairs:  # from the parent form: one textarea per group
            pairs = [[t, 0] for t in _lines(raw.get("items_a"))] + [[t, 1] for t in _lines(raw.get("items_b"))]
        texts = [p[0] for p in pairs if p[0]]
        if not 4 <= len(texts) <= 8 or len(_unique(texts)) != len(texts) or len({p[1] for p in pairs}) < 2:
            raise ValueError("enter 4 to 8 different items, with at least one in each group")
        payload = {"groups": groups, "items": pairs}
    else:  # order
        items = _lines(raw.get("items"))
        if not 3 <= len(items) <= 6 or len(_unique(items)) != len(items):
            raise ValueError("enter 3 to 6 different items, in the correct order")
        payload = {"items": items}

    if subject == "math" and qtype in ("entry", "choice"):
        warning = verify_arithmetic(prompt, answer)
        if warning:
            payload["flag"] = warning
    return qtype, payload, prompt, _text(raw.get("hint"), 300), _text(raw.get("explanation"), 600)


def _shuffled(values: list) -> list:
    out = list(values)
    for _ in range(10):
        random.shuffle(out)
        if out != values or len(set(values)) < 2:
            break
    return out


def client_view(qtype: str, payload: dict) -> dict:
    """What the child's browser may see. Never contains the answer as a field."""
    if qtype == "choice":
        return {"choices": _shuffled(payload["choices"])}
    if qtype == "letters":
        return {"tiles": _shuffled(list(payload["word"]))}
    if qtype == "order":
        return {"items": _shuffled(payload["items"])}
    if qtype == "sort":
        return {"groups": payload["groups"], "sort_items": _shuffled([p[0] for p in payload["items"]])}
    return {}


def solution(qtype: str, payload: dict, prompt: str, subject: str):
    """The correct submission value (used for reveal-after-misses and in tests)."""
    if qtype == "entry":
        return prompt if subject == "typing" else payload["answer"]
    if qtype == "choice":
        return payload["choices"][0]
    if qtype == "letters":
        return payload["word"]
    if qtype == "sort":
        return [list(p) for p in payload["items"]]
    return list(payload["items"])


def describe_solution(qtype: str, payload: dict, prompt: str, subject: str) -> str:
    value = solution(qtype, payload, prompt, subject)
    if qtype == "sort":
        groups = payload["groups"]
        return "; ".join(f"{groups[g]}: " + ", ".join(t for t, gi in value if gi == g) for g in (0, 1))
    return " → ".join(value) if isinstance(value, list) else str(value)


def check(subject: str, qtype: str, payload: dict, prompt: str, submitted, accuracy: int):
    """Score a submission. Returns (passed, score 0-100)."""
    if qtype == "order":
        ok = isinstance(submitted, list) and [str(s).strip() for s in submitted] == payload["items"]
        return ok, 100 if ok else 0
    if qtype == "sort":
        try:
            given = {str(text).strip(): int(group) for text, group in submitted}
        except (TypeError, ValueError):
            return False, 0
        ok = given == {text: group for text, group in payload["items"]}
        return ok, 100 if ok else 0
    if not isinstance(submitted, str):
        return False, 0
    submitted = submitted.strip()
    if qtype == "letters":
        ok = submitted.lower() == payload["word"]
        return ok, 100 if ok else 0
    if qtype == "choice":
        ok = submitted == payload["choices"][0]
        return ok, 100 if ok else 0
    expected = solution("entry", payload, prompt, subject).strip()
    if subject == "typing":
        score = typing_score(expected, submitted)
        return score >= accuracy, score
    if submitted.lower() == expected.lower():
        return True, 100
    try:  # accept "63.0" for "63"
        if float(submitted) == float(expected):
            return True, 100
    except ValueError:
        pass
    return False, 0
