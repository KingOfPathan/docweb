"""Text of old Word (.doc) and PowerPoint (.ppt) files, Office 97 to 2003, with the standard library only.

The readers in Debian for these files are old C programs with open memory faults, and LibreOffice takes more than
300 MB. Plain Python cannot be made to write outside its memory, so a hostile file can at worst fail.
Sources: Microsoft [MS-CFB], [MS-DOC] and [MS-PPT]. Macros are not looked at.
"""
import re
import struct
import time

SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
MAX_STEPS = 2_000_000      # records or pieces in one file. A real file has a few thousand
SECONDS = 120              # for one file. A real one takes less than one second
PADDED_CELLS = 100_000     # one very wide row must not make thousands of short ones as wide


class Damaged(Exception):
    """The file does not follow the format."""


class Locked(Exception):
    """The file is protected by a password."""


class TooOld(Exception):
    """Written by a version before Office 97, which used another format."""


class Clock:
    """Stops a file that was made to keep the reader busy."""

    def __init__(self):
        self.end, self.steps = time.monotonic() + SECONDS, 0

    def tick(self):
        self.steps += 1
        if self.steps > MAX_STEPS or self.steps % 256 == 0 and time.monotonic() > self.end:
            raise Damaged("too much work for one file")


def u16(data, at):
    if at < 0 or at + 2 > len(data):
        raise Damaged("ends too early")
    return struct.unpack_from("<H", data, at)[0]


def u32(data, at):
    if at < 0 or at + 4 > len(data):
        raise Damaged("ends too early")
    return struct.unpack_from("<I", data, at)[0]


def streams(data):
    """Name -> function that returns the content, for the streams at the top level and below."""
    if data[:8] != SIGNATURE:
        raise Damaged("not an Office 97 to 2003 file")
    size, small = {9: 512, 12: 4096}.get(u16(data, 30)), 64
    if not size or u16(data, 32) != 6:
        raise Damaged("impossible sector size")
    sectors = len(data) // size + 1

    def sector(n):
        return data[(n + 1) * size:(n + 2) * size]

    def table(numbers):
        raw = b"".join(sector(n).ljust(size, b"\xff") for n in numbers)
        return struct.unpack(f"<{len(raw) // 4}I", raw)

    def chain(first, fat, limit):
        out, seen, n = [], set(), first
        while n < 0xFFFFFFFA:
            if n in seen or n >= len(fat) or len(out) > limit:
                raise Damaged("broken chain of sectors")
            seen.add(n)
            out.append(n)
            n = fat[n]
        return out

    parts = [n for n in struct.unpack_from("<109I", data.ljust(512, b"\xff"), 76)]
    extra, seen = u32(data, 68), set()
    while extra < 0xFFFFFFFA:
        if extra in seen or extra >= sectors:
            raise Damaged("broken list of sectors")
        seen.add(extra)
        more = table([extra])
        parts += more[:-1]
        extra = more[-1]
    fat = table([n for n in dict.fromkeys(parts) if n < sectors])     # each once, so never more than the file itself
    folder = b"".join(sector(n) for n in chain(u32(data, 48), fat, sectors))
    small_fat = table(chain(u32(data, 60), fat, sectors)) if u32(data, 60) < 0xFFFFFFFA else ()
    cutoff, small_box, found = u32(data, 56), b"", {}
    for at in range(0, len(folder) - 127, 128):
        length = u16(folder, at + 64)
        name = folder[at:at + max(0, min(length, 64) - 2)].decode("utf-16-le", "replace")
        kind, first, total = folder[at + 66], u32(folder, at + 116), u32(folder, at + 120)
        if kind == 5 and total:
            small_box = b"".join(sector(n) for n in chain(first, fat, sectors))
        elif kind == 2:
            found.setdefault(name, (first, total))

    def content(first, total):
        if not total:
            return b""
        if total < cutoff:
            return b"".join(small_box[n * small:(n + 1) * small]
                            for n in chain(first, small_fat, len(small_fat)))[:total]
        return b"".join(sector(n) for n in chain(first, fat, sectors))[:total]

    return {name: (lambda place=place: content(*place)) for name, place in found.items()}


# ---------- Word ----------

def paragraph_marks(main, table, at, length, clock):
    """End of each paragraph in the file -> (heading level, stands in a table, ends a table row)."""
    marks = {}
    count = (length - 4) // 8
    for i in range(max(0, count)):
        clock.tick()
        page = (u32(table, at + 4 * (count + 1) + 4 * i) & 0x3FFFFF) * 512
        block = main[page:page + 512]
        if len(block) < 512:
            continue
        runs = block[511]
        for r in range(min(runs, 29)):
            end = u32(block, 4 * (r + 1))
            place = block[4 * (runs + 1) + 13 * r] * 2 if 4 * (runs + 1) + 13 * r < 511 else 0
            if not place:
                continue
            size, start = block[place] * 2 - 1, place + 1
            if size < 0 and place + 1 < 512:
                size, start = block[place + 1] * 2, place + 2
            props = block[start:start + max(0, size)]
            style = u16(props, 0) if len(props) >= 2 else 0
            inside = row_end = False
            p = 2
            while p + 2 < len(props):
                clock.tick()
                code = u16(props, p)
                p += 2
                kind = code >> 13
                width = {0: 1, 1: 1, 2: 2, 3: 4, 4: 2, 5: 2, 7: 3}.get(kind)
                if code == 0xD608:             # the table definition has a length of two bytes, one too high
                    width = u16(props, p) + 1 if p + 2 <= len(props) else len(props)
                elif width is None:
                    width = props[p] + 1
                if code in (0x2416, 0x244B):
                    inside = bool(props[p])
                elif code in (0x2417, 0x244C):
                    row_end = bool(props[p])
                p += width
            marks[end] = (style if 1 <= style <= 6 else 0, inside, row_end)
    return marks


def without_fields(text, drop=()):
    """Word keeps the instruction of a field before its result. Only the result is text."""
    out, stack, shown = [], [], True        # stack: [instruction so far, result has begun, keep the result]
    for ch in text:
        if ch == "\x13":
            if len(stack) == 100:
                raise Damaged("too many fields inside each other")
            stack.append(["", False, True])
            shown = False
        elif ch == "\x14" and stack:
            stack[-1][1] = True
            stack[-1][2] = not stack[-1][0].strip().upper().startswith(tuple(drop) or ("\0",))
            shown = all(s[2] and s[1] for s in stack)
        elif ch == "\x15" and stack:
            stack.pop()
            shown = all(s[2] and s[1] for s in stack)
        elif stack and not stack[-1][1]:
            stack[-1][0] += ch if len(stack[-1][0]) < 200 else ""
        elif shown:
            out.append(ch)
    return "".join(out)


SWAP = {0x0B: "\n", 0x0E: "\n", 0x1E: "-", 0x1F: None, 0xAD: None, 0x01: None, 0x02: None, 0x03: None, 0x04: None,
        0x05: None, 0x08: None, 0x28: "("}


def cleaned(text):
    return text.translate(SWAP)


def table_lines(rows):
    width = max(map(len, rows), default=0)
    fill = width if width * len(rows) <= PADDED_CELLS else 0
    lines = ["| " + " | ".join(row + [""] * (fill - len(row))) + " |" for row in rows]
    return "\n".join(lines[:1] + ["|" + "---|" * width] * bool(lines) + lines[1:])


def doc_text(data):
    """(text of the body, [(heading, text)] for notes, comments, headers and text boxes)"""
    parts, clock = streams(data), Clock()
    if "EncryptedPackage" in parts:
        raise Locked("protected by a password")
    if "WordDocument" not in parts:
        raise Damaged("no Word text inside")
    main = parts["WordDocument"]()
    if u16(main, 0) != 0xA5EC:
        raise TooOld("written by a version before Word 97") if u16(main, 0) in (0xA5DC, 0xA59B, 0xA59C, 0xA697) \
            else Damaged("no Word text inside")
    if u16(main, 2) < 0xC1:
        raise TooOld("written by a version before Word 97")
    flags = u16(main, 10)
    if flags & 0x0100:
        raise Locked("protected by a password")
    name = "1Table" if flags & 0x0200 else "0Table"
    if name not in parts:
        raise Damaged("the table of the text is missing")
    table = parts[name]()
    at, length = u32(main, 0x1A2), u32(main, 0x1A6)
    clx = table[at:at + length]
    p = 0
    while p < len(clx) and clx[p] == 1:
        p += 3 + u16(clx, p + 1)
    if p >= len(clx) or clx[p] != 2:
        raise Damaged("the list of text pieces is missing")
    count = (u32(clx, p + 1) - 4) // 12
    p += 5
    if not 0 < count <= len(clx) // 12:
        raise Damaged("the list of text pieces is broken")
    marks = paragraph_marks(main, table, u32(main, 0x102), u32(main, 0x106), clock)
    text, ends, total = [], {}, 0       # ends: position of a paragraph end in the text -> its marks
    for i in range(count):
        length = u32(clx, p + 4 * i + 4) - u32(clx, p + 4 * i)
        place = u32(clx, p + 4 * (count + 1) + 8 * i + 2)
        narrow = bool(place & 0x40000000)
        start = (place & 0x3FFFFFFF) // (2 if narrow else 1)
        width = 1 if narrow else 2
        if length < 0 or start + length * width > len(main):
            raise Damaged("a text piece lies outside the file")
        if total + length > len(main):             # every letter needs its own place, a piece used twice is hostile
            raise Damaged("more text than the file can hold")
        raw = main[start:start + length * width]
        piece = raw.decode("cp1252", "replace") if narrow else raw.decode("utf-16-le", "surrogatepass")
        if len(piece) != length:                   # letters outside the basic plane count as two
            piece = "".join(chr(c) if not 0xD800 <= c < 0xE000 else "\ufffd"
                            for c in struct.unpack(f"<{length}H", raw))
        for m in re.finditer("[\r\x07\x0c]", piece):
            mark = marks.get(start + (m.start() + 1) * width)
            if mark:
                ends[total + m.start()] = mark
        text.append(piece)
        total += length
    text = "".join(text)
    sizes = [u32(main, 0x4C + 4 * i) for i in (0, 1, 2, 4, 5, 6, 7)]   # body, footnotes, headers, comments, endnotes, text boxes
    places, begin = [], 0
    for size in sizes:
        places.append((begin, min(begin + size, len(text))))
        begin = min(begin + size, len(text))
    body = lay_out(text, ends, *places[0], clock)
    notes = []
    for title, (a, b) in zip(("### Footnotes", "### Top and bottom of the pages", "### Comments", "### Endnotes",
                              "### Text boxes", None), places[1:]):
        lines, seen = [], set()
        for line in re.split("[\r\x07\x0c]", without_fields(text[a:b], ("PAGE", "NUMPAGES", "SECTIONPAGES"))):
            line = cleaned(line).strip()
            if title == "### Top and bottom of the pages" and (line in seen or not re.search(r"[^\W_]", line)):
                continue
            seen.add(line)
            if line:
                lines.append(line)
        if lines and title is None:                # text boxes in headers belong to the headers
            title = "### Text boxes at the top and bottom of the pages"
        if lines:
            notes.append((title, "\n\n".join(lines)))
    return body, notes


def lay_out(text, ends, begin, end, clock):
    """Paragraphs, headings and tables of one part of the text."""
    out, rows, cells, cell = [], [], [], []

    def close_table():
        nonlocal cells, cell
        if cell:
            cells.append(" ".join(cell))
        if cells:
            rows.append(cells)
        if rows:
            out.append(table_lines(rows))
        rows.clear()
        cells, cell = [], []

    start = begin
    pieces = [(m.start(), m.group()) for m in re.finditer("[\r\x07\x0c]", text[begin:end])]
    pieces = [(begin + at, ch) for at, ch in pieces]
    if not pieces or pieces[-1][0] < end - 1:
        pieces.append((end, "\r"))
    open_fields = ""                               # a field can run over several paragraphs
    for at, ch in pieces:
        clock.tick()
        raw = open_fields + text[start:at]
        start = at + 1
        if raw.count("\x13") > raw.count("\x15") and len(raw) < 20_000:
            open_fields = raw + "\n"
            continue
        open_fields = ""
        words = cleaned(without_fields(raw)).strip()
        level, inside, row_end = ends.get(at, (0, ch == "\x07", False))
        if row_end:
            if cells or cell:
                cells += [" ".join(cell)] if cell else []
                rows.append(cells)
            cells, cell = [], []
        elif inside or ch == "\x07":
            if words:
                cell.append(" ".join(words.split()).replace("|", "\\|"))
            if ch == "\x07":
                cells.append(" ".join(cell))
                cell = []
        else:
            if rows or cells or cell:
                close_table()
            if words:
                out.append("#" * level + " " + " ".join(words.split()) if level else words)
    close_table()
    return "\n\n".join(out)


# ---------- PowerPoint ----------

class Records:
    """The records of a presentation. A record is a head of eight bytes and its content."""

    def __init__(self, data):
        self.data, self.clock, self.read = data, Clock(), 0

    def head(self, at):
        self.clock.tick()
        info, kind, length = u16(self.data, at), u16(self.data, at + 2), u32(self.data, at + 4)
        return info & 15, info >> 4, kind, at + 8, min(at + 8 + length, len(self.data))

    def inside(self, begin, end):
        while begin + 8 <= end:
            ver, instance, kind, a, b = self.head(begin)
            yield ver, instance, kind, a, min(b, end)
            begin = b

    def texts(self, begin, end, depth=0):
        """(kind, text) of everything written below, in the order of the file. Kind 0x0F9E is a link to the outline."""
        for ver, _, kind, a, b in self.inside(begin, end):
            if kind in (0x0FA0, 0x0FA8):
                self.read += b - a
                if self.read > 2 * len(self.data):       # the same slide named again and again
                    raise Damaged("more text than the file can hold")
            if kind == 0x0FA0:
                yield kind, self.data[a:b - (b - a) % 2].decode("utf-16-le", "replace")
            elif kind == 0x0FA8:
                yield kind, self.data[a:b].decode("latin-1")
            elif kind == 0x0F9E and b - a >= 4:
                yield kind, u32(self.data, a)
            elif ver == 15 and depth < 40:
                yield from self.texts(a, b, depth + 1)


def lines_of(text):
    text = text.replace("\r", "\n").replace("\x0b", "\n")
    return [line.strip() for line in text.split("\n") if line.strip()]


def ppt_slides(data):
    """[(paragraphs of the slide, paragraphs of the speaker notes)] in the order of the show"""
    parts = streams(data)
    if "EncryptedPackage" in parts:
        raise Locked("protected by a password")
    if "PowerPoint Document" not in parts:
        raise TooOld("written by a version before PowerPoint 97") if {"PP40", "PP04"} & set(parts) \
            else Damaged("no PowerPoint text inside")
    if "EncryptedSummary" in parts:
        raise Locked("protected by a password")
    data = parts["PowerPoint Document"]()
    user = parts["Current User"]() if "Current User" in parts else b""
    if len(user) >= 20 and u32(user, 12) == 0xF3D1C4DF:
        raise Locked("protected by a password")
    rec, places, main = Records(data), {}, None
    edit, seen = u32(user, 16) if len(user) >= 20 else 0, set()
    while edit and edit not in seen:                # the newest change comes first and counts
        seen.add(edit)
        _, _, kind, a, b = rec.head(edit)
        if kind != 0x0FF5 or b - a < 20:
            raise Damaged("the list of changes is broken")
        if b - a >= 32:
            raise Locked("protected by a password")
        main = u32(data, a + 16) if main is None else main
        _, _, kind, p, end = rec.head(u32(data, a + 12))
        while kind == 0x1772 and p + 4 <= end:
            first = u32(data, p)
            p += 4
            for n in range(first >> 20):
                if p + 4 > end:
                    break
                rec.clock.tick()
                places.setdefault((first & 0xFFFFF) + n, u32(data, p))
                p += 4
        edit = u32(data, a + 8)
    if len(user) >= 8 and u16(user, 2) != 0x0FF6:
        raise TooOld("written by a version before PowerPoint 97")
    if main not in places:
        raise Damaged("the list of slides is missing")
    _, _, kind, a, b = rec.head(places[main])
    if kind != 0x03E8:
        raise Damaged("the list of slides is missing")
    lists = {0: [], 2: []}
    for _, instance, kind, a, b in rec.inside(a, b):
        if kind == 0x0FF0 and instance in lists:
            for _, _, kind, c, d in rec.inside(a, b):
                if kind == 0x03F3 and d - c >= 16:
                    lists[instance].append((u32(data, c), u32(data, c + 12), []))
                elif lists[instance] and kind in (0x0FA0, 0x0FA8):
                    lists[instance][-1][2].append(data[c:d - (d - c) % 2].decode("utf-16-le", "replace")
                                                  if kind == 0x0FA0 else data[c:d].decode("latin-1"))
                elif lists[instance] and kind == 0x0F9F:
                    lists[instance][-1][2].append(None)      # a new text begins, even when it is empty

    def paragraphs(place, outline):
        # after None comes the text of that number, or nothing
        numbered = []
        for item in outline:
            if item is None:
                numbered.append("")
            elif numbered:
                numbered[-1] += item
            else:
                numbered.append(item)
        if place not in places:
            return [line for text in numbered for line in lines_of(text)], None
        _, _, _, a, b = rec.head(places[place])
        note, found, used = None, [], set()
        for _, _, kind, c, d in rec.inside(a, b):
            if kind == 0x03EF and d - c >= 20:
                note = u32(data, c + 16)
        for kind, text in rec.texts(a, b):
            if kind == 0x0F9E:
                if text in used or text >= len(numbered):
                    continue
                used.add(text)
                text = numbered[text]
            found += lines_of(text)
        missing = [line for i, text in enumerate(numbered) if i not in used for line in lines_of(text)]
        there = set(found)
        return [line for line in missing if line not in there] + found, note

    slides = []
    notes = {number: (place, outline) for place, number, outline in lists[2]}
    for place, _, outline in lists[0]:
        shown, note = paragraphs(place, outline)
        said = paragraphs(*notes[note])[0] if note in notes else []
        slides.append((shown, [line for line in said if line != "*"]))      # * stands for the page number
    return slides
