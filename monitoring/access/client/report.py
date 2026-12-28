"""Small, terminal-only renderer for Holmes reports. No ANSI or HTML execution."""
import re
import textwrap
import unicodedata

ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
DIVIDER = re.compile(r":?-{2,}:?")
FENCE = re.compile(r"^(\x60{3,}|~{3,})(.*)$")


def clean(line):
    return "".join(c for c in ANSI.sub("", line.expandtabs(4)) if c.isprintable())


def cells(s):
    return sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def fit(s, width):
    result = []
    for c in s:
        width -= cells(c)
        if width < 0:
            break
        result.append(c)
    return "".join(result)


def inline(s):
    s = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"\1 (\2)", s)
    s = re.sub(r"(\*\*|__)(.+?)\1", r"\2", s)
    s = re.sub(r"(?<!\w)\*([^*]+)\*(?!\w)", r"\1", s)
    return re.sub(r"\x60([^\x60]+)\x60", r"\1", s)


def columns(line):
    return [inline(c.strip().replace(r"\|", "|")) for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def render(text, width):
    width = max(8, width)
    out = []

    def add(s, style="", prefix="", code=False):
        room = max(2, width - cells(prefix))
        parts = ([s] if code else textwrap.wrap(s, room, break_on_hyphens=False)) or [""]
        for part in parts:
            while True:
                piece = fit(part, room)
                if code and len(piece) < len(part):
                    split = max(piece.rfind(" "), piece.rfind("("), piece.rfind(","))
                    if split >= room // 3:
                        piece = piece[:split+1]
                out.append((prefix + piece, style))
                if not code:
                    prefix = " " * cells(prefix)
                part = part[len(piece):]
                if not part:
                    break

    def space():
        if out and out[-1][0]:
            out.append(("", ""))

    def table(rows):
        n = max(map(len, rows))
        for row in rows:
            row.extend([""] * (n - len(row)))
        sizes = [max(map(cells, col)) for col in zip(*rows)]
        if sum(sizes) + 3 * (n - 1) <= width:
            for index, row in enumerate(rows):
                line = " │ ".join(v + " " * (size-cells(v)) for v, size in zip(row, sizes))
                out.append((line.rstrip(), "heading" if not index else ""))
                if not index:
                    out.append(("─┼─".join("─"*size for size in sizes), "code"))
        else:
            for row in rows[1:]:
                space()
                for i, (label, value) in enumerate(zip(rows[0], row)):
                    add((label + ": " if label else "") + (value or "—"), "" if i else "heading")
        space()

    lines = [clean(s) for s in text.splitlines()]
    fence = None
    i = 0
    while i < len(lines):
        raw = lines[i]
        s = raw.strip()
        i += 1
        if fence:
            if s.startswith(fence):
                fence = None
                space()
            else:
                add(raw, "code", "│ ", code=True)
            continue
        if s.startswith("<<") and s.endswith(">>") and '"tool_call_id"' in s:
            continue
        match = FENCE.match(s)
        if match:
            fence = match[1]
            space()
            if match[2]:
                add(match[2].strip().upper(), "heading")
            continue
        if not s:
            space()
            continue
        if "|" in s and i < len(lines) and "|" in lines[i] and all(DIVIDER.fullmatch(c) for c in columns(lines[i])):
            rows = [columns(s)]
            i += 1
            while i < len(lines) and "|" in lines[i]:
                rows.append(columns(lines[i]))
                i += 1
            table(rows)
            continue
        if re.fullmatch(r"-{3,}|\*{3,}|_{3,}", s):
            space()
            continue
        title = re.match(r"^#{1,6}\s+(.+)", s)
        bullet = re.match(r"^([-+*]|\d+[.)])\s+(.+)", s)
        if title or (s.startswith("**") and s.endswith("**")):
            space()
            add(inline(title[1] if title else s), "heading")
        elif bullet:
            add(inline(bullet[2]), prefix=("•" if len(bullet[1]) == 1 else bullet[1]) + " ")
        elif s.startswith("> "):
            add(inline(s[2:]), "code", "│ ")
        else:
            add(inline(s))
    return out or [("", "")]
