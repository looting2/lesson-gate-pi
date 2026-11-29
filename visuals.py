"""Curriculum pictures for Lesson Gate questions: Common Core Grade 3 math diagrams drawn as SVG.

Claude (or a parent) describes a picture with a few numbers, for example
{"type": "clock", "hour": 3, "minute": 45}. This module validates those numbers, works out what the
picture shows (so an answer that does not match the picture can be rejected), and draws it.
Pure functions: no web or database code. Text in pictures is always XML-escaped.
"""
import math
import re
from fractions import Fraction
from xml.sax.saxutils import escape

STANDARDS = {
    "clock": "3.MD.A.1 Tell and write time to the nearest minute",
    "fraction": "3.NF.A.1 Understand fractions as parts of a whole",
    "array": "3.OA.A.1 Interpret products of whole numbers (equal groups, arrays)",
    "number_line": "3.NF.A.2 Fractions and whole numbers on a number line",
    "bar_graph": "3.MD.B.3 Picture graphs and bar graphs",
    "area": "3.MD.C.6 Measure area by counting unit squares",
    "perimeter": "3.MD.D.8 Perimeter of polygons",
    "money": "2.MD.C.8 Money: coins and bills (review)",
    "base_ten": "3.NBT.A Place value (hundreds, tens, ones)",
    "set_clock": "3.MD.A.1 Tell and write time to the nearest minute",
    "shade_fraction": "3.NF.A.1 Understand fractions as parts of a whole",
}
LABELS = {
    "clock": "Clock", "fraction": "Fraction", "array": "Array / equal groups", "number_line": "Number line",
    "bar_graph": "Bar or picture graph", "area": "Area on a grid", "perimeter": "Perimeter on a grid",
    "money": "Coins and bills", "base_ten": "Base-ten blocks",
}
COINS = {"quarter": 25, "dime": 10, "nickel": 5, "penny": 1}
BILLS = {"one": 100, "five": 500}
BLUE, LIGHT, INK = "#2563eb", "#bfdbfe", "#172554"


def _int(params, key, low, high, default=None):
    value = params.get(key, default)
    try:
        value = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"'{key}' must be a whole number")
    if not low <= value <= high:
        raise ValueError(f"'{key}' must be between {low} and {high}")
    return value


# --------------------------------------------------------------------------
# Validation: returns clean params (only known keys, checked numbers)
# --------------------------------------------------------------------------
def validate(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("a picture must be described as an object")
    kind = str(raw.get("type", ""))
    if kind == "clock":
        return {"type": kind, "hour": _int(raw, "hour", 1, 12), "minute": _int(raw, "minute", 0, 59)}
    if kind == "fraction":
        shape = raw.get("shape", "bar")
        if shape not in ("bar", "circle"):
            raise ValueError("a fraction picture is a 'bar' or a 'circle'")
        parts = _int(raw, "parts", 2, 12)
        return {"type": kind, "shape": shape, "parts": parts, "shaded": _int(raw, "shaded", 0, parts)}
    if kind == "array":
        item = raw.get("item", "dot")
        if item not in ("dot", "star", "square", "apple"):
            raise ValueError("array items are dot, star, square or apple")
        return {"type": kind, "rows": _int(raw, "rows", 1, 10), "cols": _int(raw, "cols", 1, 10), "item": item}
    if kind == "number_line":
        start = _int(raw, "start", 0, 100)
        end = _int(raw, "end", start + 1, start + 20)
        per_unit = _int(raw, "ticks_per_unit", 1, 8, 1)
        if (end - start) * per_unit > 40:
            raise ValueError("too many ticks on the number line (at most 40)")
        return {"type": kind, "start": start, "end": end, "ticks_per_unit": per_unit,
                "mark": _int(raw, "mark", 0, (end - start) * per_unit)}
    if kind == "bar_graph":
        style = raw.get("style", "bar")
        if style not in ("bar", "picture"):
            raise ValueError("a graph is a 'bar' or 'picture' graph")
        scale = _int(raw, "scale", 1, 10, 1)
        if scale not in (1, 2, 5, 10):
            raise ValueError("the graph scale is 1, 2, 5 or 10")
        items = raw.get("categories") or []
        if not isinstance(items, list) or not 2 <= len(items) <= 6:
            raise ValueError("a graph needs 2 to 6 categories")
        cats = []
        for item in items:
            label = re.sub(r"\s+", " ", str((item or {}).get("label", ""))).strip()[:14]
            value = _int(item or {}, "value", 0, 50)
            if not label:
                raise ValueError("every graph category needs a label")
            if style == "picture" and value % scale:
                raise ValueError("in a picture graph each value must be a multiple of the scale")
            cats.append({"label": label, "value": value})
        if len({c["label"].lower() for c in cats}) != len(cats):
            raise ValueError("graph labels must be different")
        title = re.sub(r"\s+", " ", str(raw.get("title", ""))).strip()[:40]
        return {"type": kind, "style": style, "scale": scale, "title": title, "categories": cats}
    if kind in ("area", "perimeter"):
        rects = raw.get("rects") or [[0, 0, raw.get("width"), raw.get("height")]]
        if not isinstance(rects, list) or not 1 <= len(rects) <= 3:
            raise ValueError("a grid shape is 1 to 3 rectangles")
        clean = []
        for r in rects:
            if not isinstance(r, (list, tuple)) or len(r) != 4:
                raise ValueError("each rectangle is [x, y, width, height]")
            x, y, w, h = (_int({"v": v}, "v", 0, 12) for v in r)
            if w < 1 or h < 1 or x + w > 12 or y + h > 12:
                raise ValueError("rectangles must fit on a 12 by 12 grid")
            clean.append([x, y, w, h])
        cells = _cells(clean)
        if not _connected(cells):
            raise ValueError("the rectangles must touch to make one shape")
        return {"type": kind, "rects": clean, "labels": bool(raw.get("labels", kind == "perimeter"))}
    if kind == "money":
        coins = {c: _int(raw.get("coins") or {}, c, 0, 10, 0) for c in COINS}
        bills = {b: _int(raw.get("bills") or {}, b, 0, 5, 0) for b in BILLS}
        if not any(coins.values()) and not any(bills.values()):
            raise ValueError("show at least one coin or bill")
        return {"type": kind, "coins": coins, "bills": bills}
    if kind == "base_ten":
        values = {k: _int(raw, k, 0, 9, 0) for k in ("hundreds", "tens", "ones")}
        if not any(values.values()):
            raise ValueError("show at least one block")
        return {"type": kind, **values}
    raise ValueError(f"unknown picture type '{kind}'")


def _cells(rects) -> set:
    return {(x + i, y + j) for x, y, w, h in rects for i in range(w) for j in range(h)}


def _connected(cells) -> bool:
    if not cells:
        return False
    seen, todo = set(), [next(iter(cells))]
    while todo:
        x, y = todo.pop()
        if (x, y) in seen:
            continue
        seen.add((x, y))
        todo += [n for n in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)) if n in cells]
    return seen == cells


def perimeter_of(cells) -> int:
    return sum(1 for x, y in cells for n in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)) if n not in cells)


# --------------------------------------------------------------------------
# What the picture shows: (kind, value) used to check answers, or None when several answers fit
# --------------------------------------------------------------------------
def shown(v: dict):
    t = v["type"]
    if t == "clock":
        return ("time", (v["hour"] % 12, v["minute"]))
    if t == "fraction":
        return ("fraction", Fraction(v["shaded"], v["parts"]))
    if t == "array":
        return ("number", Fraction(v["rows"] * v["cols"]))
    if t == "number_line":
        return ("fraction", v["start"] + Fraction(v["mark"], v["ticks_per_unit"]))
    if t == "area":
        return ("number", Fraction(len(_cells(v["rects"]))))
    if t == "perimeter":
        return ("number", Fraction(perimeter_of(_cells(v["rects"]))))
    if t == "money":
        cents = sum(COINS[c] * n for c, n in v["coins"].items()) + sum(BILLS[b] * n for b, n in v["bills"].items())
        return ("money", cents)
    if t == "base_ten":
        return ("number", Fraction(100 * v["hundreds"] + 10 * v["tens"] + v["ones"]))
    return None  # bar graphs: many questions per graph


def graph_numbers(v: dict) -> set:
    """Numbers a bar-graph question could reasonably have as its answer (values, differences, sums)."""
    values = [c["value"] for c in v["categories"]]
    found = set(values) | {sum(values)}
    for i, a in enumerate(values):
        for b in values[i + 1:]:
            found |= {abs(a - b), a + b}
    return found


def parse_answer(kind: str, text: str):
    """Read a child's or Claude's answer as a value of the given kind; None if it can't be read."""
    s = str(text or "").strip().lower().replace(",", "")
    s = re.sub(r"\s+", " ", s)
    try:
        if kind == "time":
            m = re.fullmatch(r"(\d{1,2}):(\d{2})\s*(a\.?m\.?|p\.?m\.?)?", s)
            return (int(m.group(1)) % 12, int(m.group(2))) if m and int(m.group(2)) < 60 else None
        if kind == "money":
            m = re.fullmatch(r"\$?\s*(\d+)(?:\.(\d{1,2}))?", s)
            if m and ("$" in s or "." in s):
                return int(m.group(1)) * 100 + int((m.group(2) or "0").ljust(2, "0"))
            m = re.fullmatch(r"(\d+)\s*(¢|c|cents?)?", s)
            return int(m.group(1)) if m else None
        m = re.fullmatch(r"(\d+) (\d+)/(\d+)", s)  # mixed number "1 3/4"
        if m:
            return int(m.group(1)) + Fraction(int(m.group(2)), int(m.group(3)))
        return Fraction(s)  # "12", "3/8", "0.75"
    except (ValueError, ZeroDivisionError, AttributeError):
        return None


def answer_matches(kind: str, value, text: str) -> bool:
    given = parse_answer(kind, text)
    if given is None:
        return False
    if kind in ("fraction", "number"):
        return Fraction(given) == Fraction(value)
    return given == value


def canonical(kind: str, value) -> str:
    if kind == "time":
        return f"{value[0] or 12}:{value[1]:02d}"
    if kind == "money":
        return f"${value // 100}.{value % 100:02d}" if value >= 100 else f"{value}¢"
    value = Fraction(value)
    if value.denominator == 1:
        return str(value.numerator)
    whole, rest = divmod(value.numerator, value.denominator)
    return f"{whole} {rest}/{value.denominator}" if whole else f"{rest}/{value.denominator}"


# --------------------------------------------------------------------------
# Drawing
# --------------------------------------------------------------------------
def _svg(width: int, height: int, body: str, label: str) -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}" role="img" aria-label="{escape(label, {chr(34): "&quot;"})}">'
            f'<rect width="{width}" height="{height}" fill="#ffffff"/>{body}</svg>')


def _text(x, y, text, size=16, anchor="middle", weight="700", fill=INK):
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-family="system-ui, sans-serif" font-size="{size}" '
            f'font-weight="{weight}" fill="{fill}" text-anchor="{anchor}">{escape(str(text))}</text>')


def clock_face(hour=None, minute=None, size=240) -> str:
    c, r = size / 2, size / 2 - 12
    parts = [f'<circle cx="{c}" cy="{c}" r="{r}" fill="#f8fafc" stroke="{INK}" stroke-width="5"/>']
    for i in range(60):
        a = math.radians(i * 6)
        inner = r - (14 if i % 5 == 0 else 7)
        parts.append(f'<line x1="{c + inner * math.sin(a):.1f}" y1="{c - inner * math.cos(a):.1f}" '
                     f'x2="{c + (r - 2) * math.sin(a):.1f}" y2="{c - (r - 2) * math.cos(a):.1f}" '
                     f'stroke="{INK}" stroke-width="{3 if i % 5 == 0 else 1.5}"/>')
    for n in range(1, 13):
        a = math.radians(n * 30)
        parts.append(_text(c + (r - 32) * math.sin(a), c - (r - 32) * math.cos(a) + 7, n, size=20))
    if hour is not None:
        ha, ma = math.radians((hour % 12 + minute / 60) * 30), math.radians(minute * 6)
        parts.append(f'<line x1="{c}" y1="{c}" x2="{c + r * 0.5 * math.sin(ha):.1f}" '
                     f'y2="{c - r * 0.5 * math.cos(ha):.1f}" stroke="{INK}" stroke-width="9" stroke-linecap="round"/>')
        parts.append(f'<line x1="{c}" y1="{c}" x2="{c + r * 0.8 * math.sin(ma):.1f}" '
                     f'y2="{c - r * 0.8 * math.cos(ma):.1f}" stroke="{BLUE}" stroke-width="5" stroke-linecap="round"/>')
    parts.append(f'<circle cx="{c}" cy="{c}" r="7" fill="{INK}"/>')
    return "".join(parts)


def render(v: dict) -> str:
    t = v["type"]
    if t == "clock":
        return _svg(240, 240, clock_face(v["hour"], v["minute"]), "A clock")
    if t == "fraction":
        return _fraction(v["shape"], v["parts"], v["shaded"])
    if t == "array":
        return _array(v)
    if t == "number_line":
        return _number_line(v)
    if t == "bar_graph":
        return _graph(v)
    if t in ("area", "perimeter"):
        return _grid(v)
    if t == "money":
        return _money(v)
    if t == "base_ten":
        return _blocks(v)
    raise ValueError("unknown picture")


def _fraction(shape, parts, shaded) -> str:
    body = []
    if shape == "bar":
        w = 400 / parts
        for i in range(parts):
            body.append(f'<rect x="{10 + i * w:.1f}" y="20" width="{w:.1f}" height="80" '
                        f'fill="{LIGHT if i < shaded else "#ffffff"}" stroke="{INK}" stroke-width="3"/>')
        return _svg(420, 120, "".join(body), "A fraction bar")
    c, r = 110, 95
    for i in range(parts):
        a0, a1 = 2 * math.pi * i / parts, 2 * math.pi * (i + 1) / parts
        x0, y0, x1, y1 = c + r * math.sin(a0), c - r * math.cos(a0), c + r * math.sin(a1), c - r * math.cos(a1)
        body.append(f'<path d="M{c},{c} L{x0:.1f},{y0:.1f} A{r},{r} 0 0 1 {x1:.1f},{y1:.1f} Z" '
                    f'fill="{LIGHT if i < shaded else "#ffffff"}" stroke="{INK}" stroke-width="3"/>')
    return _svg(220, 220, "".join(body), "A fraction circle")


def _item(kind, x, y) -> str:
    if kind == "square":
        return f'<rect x="{x - 11}" y="{y - 11}" width="22" height="22" rx="3" fill="{BLUE}"/>'
    if kind == "star":
        pts = " ".join(f"{x + (12 if i % 2 == 0 else 5) * math.sin(math.radians(i * 36)):.1f},"
                       f"{y - (12 if i % 2 == 0 else 5) * math.cos(math.radians(i * 36)):.1f}" for i in range(10))
        return f'<polygon points="{pts}" fill="#eab308"/>'
    if kind == "apple":
        return (f'<circle cx="{x}" cy="{y + 1}" r="11" fill="#dc2626"/>'
                f'<rect x="{x - 1.5}" y="{y - 15}" width="3" height="7" fill="#78350f"/>')
    return f'<circle cx="{x}" cy="{y}" r="10" fill="{BLUE}"/>'


def _array(v) -> str:
    gap = 36
    w, h = v["cols"] * gap + 20, v["rows"] * gap + 20
    body = "".join(_item(v["item"], 28 + c * gap, 28 + r * gap) for r in range(v["rows"]) for c in range(v["cols"]))
    return _svg(w, h, body, "An array of objects")


def _number_line(v) -> str:
    ticks = (v["end"] - v["start"]) * v["ticks_per_unit"]
    left, right, y = 30, 470, 60
    step = (right - left) / ticks
    body = [f'<line x1="{left - 10}" y1="{y}" x2="{right + 10}" y2="{y}" stroke="{INK}" stroke-width="3"/>']
    for i in range(ticks + 1):
        x = left + i * step
        whole = i % v["ticks_per_unit"] == 0
        body.append(f'<line x1="{x:.1f}" y1="{y - (14 if whole else 8)}" x2="{x:.1f}" y2="{y + (14 if whole else 8)}" '
                    f'stroke="{INK}" stroke-width="{3 if whole else 2}"/>')
        if whole:
            body.append(_text(x, y + 38, v["start"] + i // v["ticks_per_unit"], size=16))
    body.append(f'<circle cx="{left + v["mark"] * step:.1f}" cy="{y}" r="9" fill="#dc2626"/>')
    return _svg(500, 110, "".join(body), "A number line with a marked point")


def _graph(v) -> str:
    cats, scale = v["categories"], v["scale"]
    if v["style"] == "picture":
        rows = len(cats)
        body = [_text(250, 26, v["title"], size=18)] if v["title"] else []
        for i, cat in enumerate(cats):
            y = 60 + i * 44
            body.append(_text(110, y + 6, cat["label"], size=16, anchor="end"))
            for j in range(cat["value"] // scale):
                body.append(f'<circle cx="{134 + j * 30}" cy="{y}" r="12" fill="{BLUE}"/>')
        body.append(_text(250, 60 + rows * 44 + 6, f"Each circle = {scale}", size=14, weight="400"))
        return _svg(500, 80 + rows * 44, "".join(body), "A picture graph")
    top = max(c["value"] for c in cats)
    axis_max = max(scale, -(-top // scale) * scale)
    left, bottom, height = 60, 250, 190
    width = 70 * len(cats) + 20
    body = [_text(left + width / 2, 26, v["title"], size=18)] if v["title"] else []
    for k in range(0, axis_max + 1, scale):
        y = bottom - height * k / axis_max
        body.append(f'<line x1="{left}" y1="{y:.1f}" x2="{left + width}" y2="{y:.1f}" stroke="#e2e8f0" stroke-width="1"/>')
        body.append(_text(left - 10, y + 5, k, size=13, anchor="end", weight="400"))
    for i, cat in enumerate(cats):
        x = left + 20 + i * 70
        h = height * cat["value"] / axis_max
        body.append(f'<rect x="{x}" y="{bottom - h:.1f}" width="40" height="{h:.1f}" fill="{BLUE}"/>')
        body.append(_text(x + 20, bottom + 22, cat["label"], size=13))
    body.append(f'<line x1="{left}" y1="{bottom}" x2="{left + width}" y2="{bottom}" stroke="{INK}" stroke-width="2"/>')
    body.append(f'<line x1="{left}" y1="{bottom}" x2="{left}" y2="{bottom - height - 10}" stroke="{INK}" stroke-width="2"/>')
    return _svg(left + width + 20, bottom + 40, "".join(body), "A bar graph")


def _grid(v) -> str:
    cells = _cells(v["rects"])
    xs, ys = [x for x, _ in cells], [y for _, y in cells]
    cols, rows = max(xs) + 2, max(ys) + 2
    size, pad = 34, 30
    body = []
    for x in range(cols + 1):
        body.append(f'<line x1="{pad + x * size}" y1="{pad}" x2="{pad + x * size}" y2="{pad + rows * size}" stroke="#cbd5e1"/>')
    for y in range(rows + 1):
        body.append(f'<line x1="{pad}" y1="{pad + y * size}" x2="{pad + cols * size}" y2="{pad + y * size}" stroke="#cbd5e1"/>')
    for x, y in sorted(cells):
        body.append(f'<rect x="{pad + x * size}" y="{pad + y * size}" width="{size}" height="{size}" '
                    f'fill="{LIGHT}" stroke="{BLUE}" stroke-width="1"/>')
    if v["labels"] and len(v["rects"]) == 1:
        x, y, w, h = v["rects"][0]
        body.append(_text(pad + (x + w / 2) * size, pad + y * size - 8, f"{w} units", size=14))
        body.append(_text(pad + (x + w) * size + 8, pad + (y + h / 2) * size + 5, f"{h} units", size=14, anchor="start"))
    return _svg(pad * 2 + cols * size + 60, pad * 2 + rows * size, "".join(body), "A shape on a grid")


def _money(v) -> str:
    body, x, y, widest = [], 20, 20, 0
    for bill, cents in BILLS.items():
        for _ in range(v["bills"][bill]):
            body.append(f'<rect x="{x}" y="{y}" width="120" height="56" rx="6" fill="#dcfce7" stroke="#166534" stroke-width="2"/>')
            body.append(_text(x + 60, y + 36, f"${cents // 100}", size=24, fill="#166534"))
            widest = max(widest, x + 120)
            x += 132
            if x > 420:
                x, y = 20, y + 70
    if x != 20:
        x, y = 20, y + 70
    radius = {"quarter": 28, "dime": 21, "nickel": 25, "penny": 22}
    fill = {"quarter": "#e5e7eb", "dime": "#e5e7eb", "nickel": "#d1d5db", "penny": "#fdba74"}
    for coin, cents in COINS.items():
        for _ in range(v["coins"][coin]):
            r = radius[coin]
            body.append(f'<circle cx="{x + r}" cy="{y + 30}" r="{r}" fill="{fill[coin]}" stroke="#6b7280" stroke-width="2"/>')
            body.append(_text(x + r, y + 36, f"{cents}¢", size=14))
            widest = max(widest, x + 2 * r)
            x += 2 * r + 12
            if x > 440:
                x, y = 20, y + 70
    height = y + 80 if x != 20 else y + 10
    return _svg(widest + 20, height, "".join(body), "Coins and bills")


def _blocks(v) -> str:
    body, x, unit = [], 20, 12
    for _ in range(v["hundreds"]):
        for i in range(10):
            for j in range(10):
                body.append(f'<rect x="{x + i * unit}" y="{20 + j * unit}" width="{unit}" height="{unit}" '
                            f'fill="{LIGHT}" stroke="{BLUE}" stroke-width="1"/>')
        x += 10 * unit + 14
    for _ in range(v["tens"]):
        for j in range(10):
            body.append(f'<rect x="{x}" y="{20 + j * unit}" width="{unit}" height="{unit}" fill="#bbf7d0" stroke="#16a34a"/>')
        x += unit + 10
    for k in range(v["ones"]):
        body.append(f'<rect x="{x + (k % 3) * (unit + 4)}" y="{20 + (k // 3) * (unit + 4)}" width="{unit}" '
                    f'height="{unit}" fill="#fde68a" stroke="#ca8a04"/>')
    return _svg(max(x + 60, 200), 150, "".join(body), "Base-ten blocks")


# --------------------------------------------------------------------------
# Plain-language picture details for the parent's "Write one yourself" form
# --------------------------------------------------------------------------
EXAMPLES = {
    "clock": "3:45",
    "fraction": "bar 3/8   or   circle 1/4",
    "array": "3 x 4 stars   (rows x columns, then dots, stars, squares or apples)",
    "number_line": "0-10 at 7   or   0-2 step 1/4 at 3/4",
    "bar_graph": "Cats 5, Dogs 3, Fish 2",
    "area": "4 x 3   (width x height)",
    "perimeter": "4 x 3   (width x height)",
    "money": "2 quarters, 1 dime, 3 pennies, 1 one-dollar bill",
    "base_ten": "2 hundreds 3 tens 5 ones   or   235",
}


def from_text(kind: str, text: str) -> dict:
    """Turn the parent's short description into a validated picture."""
    t = re.sub(r"\s+", " ", (text or "").strip().lower())
    if kind == "clock":
        time = parse_answer("time", t)
        if not time:
            raise ValueError("write the clock time like 3:45")
        return validate({"type": "clock", "hour": time[0] or 12, "minute": time[1]})
    if kind == "fraction":
        m = re.fullmatch(r"(bar|circle)?\s*(\d+)\s*/\s*(\d+)", t)
        if not m:
            raise ValueError("write the fraction picture like: bar 3/8")
        return validate({"type": "fraction", "shape": m.group(1) or "bar", "shaded": m.group(2), "parts": m.group(3)})
    if kind == "array":
        m = re.fullmatch(r"(\d+)\s*[x×*]\s*(\d+)\s*(dot|star|square|apple)?s?", t)
        if not m:
            raise ValueError("write the array like: 3 x 4 stars")
        return validate({"type": "array", "rows": m.group(1), "cols": m.group(2), "item": m.group(3) or "dot"})
    if kind == "number_line":
        m = re.fullmatch(r"(\d+)\s*-\s*(\d+)(?:\s*step\s*1\s*/\s*(\d+))?\s*at\s*(.+)", t)
        if not m:
            raise ValueError("write the number line like: 0-10 at 7")
        start, end, per = int(m.group(1)), int(m.group(2)), int(m.group(3) or 1)
        value = parse_answer("fraction", m.group(4))
        if value is None or not start <= value <= end:
            raise ValueError("the marked point must be on the number line")
        mark = (value - start) * per
        if Fraction(mark).denominator != 1:
            raise ValueError("the marked point must sit on a tick mark")
        return validate({"type": "number_line", "start": start, "end": end, "ticks_per_unit": per, "mark": int(mark)})
    if kind == "bar_graph":
        cats = []
        for part in (text or "").split(","):
            m = re.fullmatch(r"\s*(.+?)\s+(\d+)\s*", part)
            if not m:
                raise ValueError("write the graph like: Cats 5, Dogs 3, Fish 2")
            cats.append({"label": m.group(1), "value": int(m.group(2))})
        top = max((c["value"] for c in cats), default=0)
        scale = 1 if top <= 12 else 2 if top <= 24 else 5
        return validate({"type": "bar_graph", "style": "bar", "scale": scale, "categories": cats})
    if kind in ("area", "perimeter"):
        m = re.fullmatch(r"(\d+)\s*[x×*]\s*(\d+)", t)
        if not m:
            raise ValueError("write the shape like: 4 x 3")
        return validate({"type": kind, "rects": [[0, 0, int(m.group(1)), int(m.group(2))]]})
    if kind == "money":
        coins, bills = {}, {}
        names = {"quarter": ("coins", "quarter"), "dime": ("coins", "dime"), "nickel": ("coins", "nickel"),
                 "penn": ("coins", "penny"), "one": ("bills", "one"), "dollar": ("bills", "one"), "five": ("bills", "five")}
        for count, word in re.findall(r"(\d+)\s*([a-z-]+)", t):
            for key, (group, name) in names.items():
                if word.startswith(key):
                    target = coins if group == "coins" else bills
                    target[name] = target.get(name, 0) + int(count)
                    break
            else:
                raise ValueError(f"unknown money word '{word}'")
        return validate({"type": "money", "coins": coins, "bills": bills})
    if kind == "base_ten":
        if re.fullmatch(r"\d{1,3}", t):
            n = int(t)
            return validate({"type": "base_ten", "hundreds": n // 100, "tens": n // 10 % 10, "ones": n % 10})
        found = {k: int(n) for n, k in re.findall(r"(\d+)\s*(hundred|ten|one)s?", t)}
        return validate({"type": "base_ten", "hundreds": found.get("hundred", 0), "tens": found.get("ten", 0),
                         "ones": found.get("one", 0)})
    raise ValueError("choose a picture type")
