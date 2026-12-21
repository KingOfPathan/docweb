"""True Arabic letters from the embedded fonts of a PDF whose ToUnicode maps are wrong.

Some PDF writers embed Arabic fonts as subsets with Identity encoding and a ToUnicode map that lists only part of
the glyphs, many of them as the wrong letter. The embedded TrueType file usually keeps its cmap (character to basic
glyph) and GSUB (basic glyph to initial, middle, final and joined shapes). Read backwards they give the letter of
every glyph. repaired() returns the PDF with rebuilt maps appended as an incremental update: the original bytes stay
as they are and only a copy is ever written.

A map is replaced only when the font proves it wrong: at least two Arabic letters of the old map disagree with the font
(maps that are right showed none), or the old map calls a kashida (stretching) stroke a letter. The broken maps also
leave out many glyphs, which then come out as nothing or as stray letters. Shapes the font does
not explain keep their old entry, unless their outline is a low flat stroke on the baseline: those are kashida and
become tatweel, which the extractor removes. Persian letter codes become their Arabic forms (Arabic documents). Every loop over font data is counted and limited, the input is
untrusted."""
import re
import struct
import unicodedata
import zlib

REPAIR_MAX = 64 * 1024 * 1024   # bytes of PDF: the repaired copy goes to the worker's /tmp, which lives in memory
FONT_MAX = 16 * 1024 * 1024     # bytes of one decompressed font or letter table
OUT_MAX = 16 * 1024 * 1024      # bytes appended to the PDF
INFLATE_MAX = 64 * 1024 * 1024  # bytes of all compressed object streams together
OBJ_MAX = 200_000               # objects in one PDF
WORK_MAX = 5_000_000            # table entries read per PDF, so hostile fonts cannot take time or memory
LIG_MAX = 8                     # letters in one glyph (a ligature)
MIN_ARABIC = 20                 # glyphs with an Arabic letter before a font counts as an Arabic font
MIN_WRONG = 2                   # letters of the old map the font contradicts before the map counts as broken (correct maps: 0)
TATWEEL = "\u0640"
PERSIAN = str.maketrans({0x6CC: 0x64A, 0x6A9: 0x643, 0x6C1: 0x647, 0x6BE: 0x647})   # Persian names some fonts give Arabic shapes
HEAD_RE = re.compile(rb"(?<![\d.])(\d{1,10})\s+(\d{1,5})\s+obj\b")   # bounded numbers: linear on long digit runs
HEX = rb"<([0-9A-Fa-f]{1,8})>"


class Budget:
    def __init__(self, n=WORK_MAX):
        self.left = n

    def spend(self, n):
        self.left -= n
        if self.left < 0:
            raise ValueError("font tables too large")


def _u16(b, o):
    return struct.unpack_from(">H", b, o)[0]


def _stream(obj):
    i = obj.find(b"stream")
    j = obj.find(b"endstream", i)
    if i < 0 or j < 0:
        raise ValueError("no stream")
    body = obj[i + 6:j].lstrip(b"\r").removeprefix(b"\n")
    if b"/FlateDecode" not in obj[:i]:
        return body[:FONT_MAX]
    d = zlib.decompressobj()
    out = d.decompress(body, FONT_MAX)
    if d.unconsumed_tail:
        raise ValueError("stream too large")
    return out


def _tables(f):
    return {f[12 + 16 * i:16 + 16 * i].decode("latin-1"): struct.unpack_from(">II", f, 20 + 16 * i)
            for i in range(min(_u16(f, 4), 64))}


def _cmap(f, t, count, budget):
    """glyph -> character from cmap formats 4 and 12, glyphs the font does not have left out."""
    o, out = t["cmap"][0], {}
    for i in range(min(_u16(f, o + 2), 16)):
        s = o + struct.unpack_from(">I", f, o + 8 + 8 * i)[0]
        fmt = _u16(f, s)
        if fmt == 4:
            seg = _u16(f, s + 6) // 2
            ends, starts, deltas, ranges = s + 14, s + 16 + 2 * seg, s + 16 + 4 * seg, s + 16 + 6 * seg
            for k in range(seg):
                end, start, delta, ro = (_u16(f, p + 2 * k) for p in (ends, starts, deltas, ranges))
                end = min(end, 0xFFFE)
                budget.spend(max(0, end - start + 1))
                for c in range(start, end + 1):
                    g = (c + delta) & 0xFFFF if ro == 0 else _u16(f, ranges + 2 * k + ro + 2 * (c - start))
                    if ro and g:
                        g = (g + delta) & 0xFFFF
                    if 0 < g < count:
                        out.setdefault(g, chr(c))
        elif fmt == 12:
            for k in range(struct.unpack_from(">I", f, s + 12)[0]):
                a, b, g = struct.unpack_from(">III", f, s + 16 + 12 * k)
                n = max(0, min(b - a + 1, count - g, 0x110000 - a))
                budget.spend(n + 1)
                for j in range(n):
                    if not 0xD800 <= a + j <= 0xDFFF:
                        out.setdefault(g + j, chr(a + j))
    return out


def _coverage(f, o, count, budget):
    if _u16(f, o) == 1:
        n = _u16(f, o + 2)
        budget.spend(n)
        return [g for g in (_u16(f, o + 4 + 2 * i) for i in range(n)) if g < count]
    glyphs = []
    for i in range(_u16(f, o + 2)):
        a, b, _ = struct.unpack_from(">HHH", f, o + 4 + 6 * i)
        b = min(b, count - 1)
        budget.spend(max(0, b - a + 1) + 1)
        glyphs += range(a, b + 1)
    return glyphs


def _substitutions(f, t, count, budget):
    """Single (one shape for another) and ligature (one shape for several letters) substitutions of GSUB."""
    o = t["GSUB"][0]
    lookups = o + _u16(f, o + 8)
    single, ligature = {}, {}
    for i in range(_u16(f, lookups)):
        lk = lookups + _u16(f, lookups + 2 + 2 * i)
        kind = _u16(f, lk)
        for j in range(_u16(f, lk + 4)):
            budget.spend(1)
            s, typ = lk + _u16(f, lk + 6 + 2 * j), kind
            if typ == 7:   # extension: the real subtable is further away
                typ, s = _u16(f, s + 2), s + struct.unpack_from(">I", f, s + 4)[0]
            if typ == 1:
                cov = _coverage(f, s + _u16(f, s + 2), count, budget)
                if _u16(f, s) == 1:
                    d = _u16(f, s + 4)
                    pairs = [(g, (g + d) & 0xFFFF) for g in cov]
                else:
                    pairs = [(g, _u16(f, s + 6 + 2 * k)) for k, g in enumerate(cov)]
                for a, b in pairs:
                    if b < count:
                        single.setdefault(a, []).append(b)
            elif typ == 4:
                for k, g in enumerate(_coverage(f, s + _u16(f, s + 2), count, budget)):
                    ls = s + _u16(f, s + 6 + 2 * k)
                    for q in range(_u16(f, ls)):
                        lg = ls + _u16(f, ls + 2 + 2 * q)
                        n = _u16(f, lg + 2)
                        budget.spend(n + 1)
                        if 1 < n <= LIG_MAX and _u16(f, lg) < count:
                            ligature.setdefault(_u16(f, lg), [g] + [_u16(f, lg + 4 + 2 * r) for r in range(n - 1)])
    return single, ligature


def thin_glyphs(font):
    """glyph -> True when its outline is a low, flat stroke on the baseline: a kashida (stretching) piece."""
    t = _tables(font)
    if not {"head", "loca", "glyf"} <= t.keys():
        return lambda g: False
    upem, wide = _u16(font, t["head"][0] + 18), _u16(font, t["head"][0] + 50)
    loca, glyf = t["loca"][0], t["glyf"][0]

    def thin(g):
        try:
            a, b = (struct.unpack_from(">II", font, loca + 4 * g) if wide else
                    (2 * x for x in struct.unpack_from(">HH", font, loca + 2 * g)))
            if b - a < 10:
                return False
            x0, y0, x1, y1 = struct.unpack_from(">hhhh", font, glyf + a + 2)
        except struct.error:
            return False
        return 0 < y1 - y0 <= 0.2 * upem and -0.1 * upem < y0 and y1 < 0.4 * upem and x1 - x0 >= y1 - y0
    return thin


def glyph_letters(font, budget=None):
    """glyph id -> text for the glyphs a TrueType file explains, or None when it has no usable cmap."""
    budget = budget or Budget()
    t = _tables(font)
    if "cmap" not in t or "maxp" not in t:
        return None
    count = _u16(font, t["maxp"][0] + 4)
    names = _cmap(font, t, count, budget)
    if "GSUB" in t:
        single, ligature = _substitutions(font, t, count, budget)
        for _ in range(4):   # shapes lead to shapes: initial form, then its stretched variant
            budget.spend(len(single) + len(ligature))
            for a, bs in single.items():
                for b in bs:
                    if a in names and b not in names:
                        names[b] = names[a]
            for out, parts in ligature.items():
                if out not in names and all(p in names for p in parts):
                    text = "".join(names[p] for p in parts)
                    if len(text) <= LIG_MAX:
                        names[out] = text
    return names


def _blocks(data, begin, end):
    """The parts between begin and end markers, scanning forward only (no regex over unclosed blocks)."""
    pos = 0
    while (i := data.find(begin, pos)) >= 0 and (j := data.find(end, i)) >= 0:
        yield data[i + len(begin):j]
        pos = j + len(end)


def old_map(cmap, budget):
    """glyph -> text of an existing ToUnicode CMap with 2-byte codes (bfchar and bfrange)."""
    out = {}
    budget.spend(len(cmap) // 16)

    def text(h):
        b = bytes.fromhex(h if len(h) % 2 == 0 else "0" + h)
        return b.decode("utf-16-be", "ignore")
    def tokens(block):   # <hex>, [ and ], read forward once
        return [m.group(1) if m.group(1) is not None else m.group(0)
                for m in re.finditer(rb"<([0-9A-Fa-f]{0,256})>|\[|\]", block)]
    for block in _blocks(cmap, b"beginbfchar", b"endbfchar"):
        t = tokens(block)
        for a, b in zip(t[0::2], t[1::2]):
            budget.spend(1)
            if a not in (b"[", b"]") and b not in (b"[", b"]") and 0 < len(a) <= 8:
                out[int(a, 16)] = text(b.decode())
    for block in _blocks(cmap, b"beginbfrange", b"endbfrange"):
        t, i = tokens(block), 0
        while i + 2 < len(t):
            a, b, i = t[i], t[i + 1], i + 2
            if a in (b"[", b"]") or b in (b"[", b"]") or not 0 < len(a) <= 8 or not 0 < len(b) <= 8:
                break   # not a range record: stop reading this block
            a, b = int(a, 16), min(int(b, 16), 0xFFFF)
            budget.spend(max(0, b - a + 1) + 1)
            if t[i] == b"[":   # one destination per code
                j = t.index(b"]", i) if b"]" in t[i:] else len(t)
                for k, d in enumerate(t[i + 1:j][:max(0, b - a + 1)]):
                    out[a + k] = text(d.decode())
                i = j + 1
                continue
            first, i = text(t[i].decode()), i + 1
            if first:
                for k in range(b - a + 1):
                    out[a + k] = first[:-1] + chr(min(ord(first[-1]) + k, 0x10FFFF))
    return out


def _arabic(text):
    return any("\u0621" <= c <= "\u064a" and c != TATWEEL or "\u0671" <= c <= "\u06d3" or "\ufb50" <= c <= "\ufefc" for c in text)


def _fold(text):
    return unicodedata.normalize("NFKC", text).translate(PERSIAN).replace(TATWEEL, "")


def _letter(text):
    """The character for the map. A ligature stays one presentation character, so that pdftotext puts the glyphs
    in order before it is split (split first, lam-alef comes out swapped). Basic shapes become basic letters."""
    if len(text) == 1 and "\ufb50" <= text <= "\ufeff":
        base = unicodedata.normalize("NFKC", text)
        text = base if len(base) == 1 else text
    elif len(text) > 1:
        text = unicodedata.normalize("NFKC", text)
    return text.translate(PERSIAN)


def merged(font_letters, old, count, thin=lambda g: False):
    """The new map for one font, or None when the old map is right and needs nothing."""
    named = [g for g, v in old.items() if _arabic(v)]
    wrong = sum(1 for g in named if _arabic(font_letters.get(g, "")) and _fold(old[g]) != _fold(font_letters[g]))
    stroke = any(g not in font_letters and thin(g) for g in named)   # a flat stroke 0.1 em high is never a letter
    if sum(1 for v in font_letters.values() if _arabic(v)) < MIN_ARABIC:
        return None
    if wrong < MIN_WRONG and not stroke:
        return None
    out = {}
    for g in range(count):
        new, was = font_letters.get(g), old.get(g)
        if new is None:   # not in the font tables: kashida when its outline says so, else the old entry
            if (was is None or _arabic(was)) and thin(g):
                out[g] = TATWEEL
            elif was is not None:
                out[g] = was
        else:   # also where the old entry agrees: the font's single ligature character keeps lam-alef in order
            out[g] = _letter(new)
    return out


def ligatures(font_letters, old):
    """For a map that is right: glyphs whose lam-alef the old map writes as two letters -> the one lam-alef character.
    Poppler puts two letters of one glyph in the wrong order, the single character it orders first and then splits."""
    return {g: font_letters[g] for g, v in old.items() if len(v) > 1 and "\ufef5" <= font_letters.get(g, "")[:1] <= "\ufefc"
            and len(font_letters[g]) == 1 and unicodedata.normalize("NFKC", font_letters[g]) == unicodedata.normalize("NFKC", v)}


def to_unicode(letters):
    """A ToUnicode CMap for 2-byte Identity codes."""
    lines = []
    for g, v in sorted(letters.items()):
        v = "".join(c for c in v if not 0xD800 <= ord(c) <= 0xDFFF)
        if v:
            lines.append("<%04X> <%s>" % (g, v.encode("utf-16-be").hex().upper()))
    out = ["/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /Rebuilt def",
           "1 begincodespacerange <0000> <FFFF> endcodespacerange"]
    for k in range(0, len(lines), 100):
        out += [f"{len(lines[k:k + 100])} beginbfchar"] + lines[k:k + 100] + ["endbfchar"]
    out.append("endcmap CMapName currentdict /CMap defineresource pop end end")
    return "\n".join(out).encode("ascii")


def repaired(data):
    """data with rebuilt ToUnicode maps for its Arabic Identity fonts, or None when there is nothing to rebuild."""
    if len(data) > REPAIR_MAX or b"/FontFile2" not in data or b"/Identity" not in data:
        return None
    if b"/Encrypt" in data:
        return None
    # Objects are found by their bytes, not through the cross-reference table. A font is used only when none of its
    # objects is written twice (an earlier version of the file), has a generation other than 0, or also sits in a
    # compressed object stream, and when no other font, also in a compressed stream, uses its ToUnicode map.
    budget, objs, seen, unsure, refs, inflated = Budget(), {}, set(), set(), {}, 0

    def count_refs(text):
        for r in re.findall(rb"/ToUnicode\s+(\d{1,10})\s+\d{1,5}\s+R", text):
            refs[int(r)] = refs.get(int(r), 0) + 1
    count_refs(data)
    heads = HEAD_RE.finditer(data)
    h = next(heads, None)
    while h:
        nxt = next(heads, None)
        if len(seen) >= OBJ_MAX:
            return None
        body = data[h.end():nxt.start() if nxt else len(data)]
        k = body.find(b"endobj")
        body, n = body[:k] if k >= 0 else body, int(h.group(1))
        if n in seen or int(h.group(2)) != 0:
            unsure.add(n)
        seen.add(n)
        objs[n] = body
        if re.search(rb"/Type\s*/ObjStm\b", body):
            try:
                inner = _stream(body)
                inflated += len(inner)
                if inflated > INFLATE_MAX:
                    return None
                first = int(re.search(rb"/First\s+(\d{1,10})", body).group(1))
                unsure.update(int(x) for x in re.findall(rb"(?<!\d)(\d{1,10})\s+\d{1,10}", inner[:first]))
                count_refs(inner)
            except (AttributeError, ValueError, zlib.error):
                return None
        h = nxt
    new, fonts, size_out = {}, {}, 0
    for n, o in objs.items():
        if b"/Type0" not in o or b"/Identity" not in o:
            continue
        try:
            tu = int(re.search(rb"/ToUnicode\s+(\d{1,10})\s+0+\s+R", o).group(1))
            if refs.get(tu) != 1:
                continue   # a map shared by several fonts stays as it is
            dn = int(re.search(rb"/DescendantFonts\s*\[?\s*(\d{1,10})\s+0+\s+R", o).group(1))
            desc = objs[dn]
            if b"/CIDToGIDMap" in desc and not re.search(rb"/CIDToGIDMap\s*/Identity", desc):
                continue   # codes are not glyph ids
            fn = int(re.search(rb"/FontDescriptor\s+(\d{1,10})\s+0+\s+R", desc).group(1))
            fd = objs[fn]
            ff = int(re.search(rb"/FontFile2\s+(\d{1,10})\s+0+\s+R", fd).group(1))
            if unsure & {n, tu, dn, fn, ff}:
                continue
            if ff not in fonts:
                fonts[ff] = None   # a font that fails is not tried again
                font = _stream(objs[ff])
                budget.spend(len(font) // 64)
                fonts[ff] = (glyph_letters(font, budget), _u16(font, _tables(font)["maxp"][0] + 4), thin_glyphs(font))
            if fonts[ff] and fonts[ff][0]:
                letters, count, thin = fonts[ff]
                cmap = _stream(objs[tu])
                old = old_map(cmap, budget)
                budget.spend(count + len(old) + len(letters))
                m = merged(letters, old, count, thin)
                lig = {} if m else ligatures(letters, old)
                end = cmap.rfind(b"endcmap")
                if m:
                    budget.spend(len(m))
                    new[tu] = to_unicode(m)
                elif lig and end >= 0:   # the old map stays byte for byte, later entries win in Poppler
                    add = "".join("<%04X> <%s>\n" % (g, v.encode("utf-16-be").hex().upper()) for g, v in sorted(lig.items()))
                    new[tu] = cmap[:end] + b"\n%d beginbfchar\n%sendbfchar\n" % (len(lig), add.encode()) + cmap[end:]
                if tu in new:
                    size_out += len(new[tu]) + 100
                    if size_out > OUT_MAX:
                        return None
        except (AttributeError, KeyError, struct.error, zlib.error, IndexError, UnicodeError):
            continue
        except ValueError:
            if budget.left < 0:
                return None   # the work limit for the whole PDF is used up
    if not new:
        return None
    starts = re.findall(rb"startxref\s+(\d+)", data)
    roots = {(int(a), int(b)) for a, b in re.findall(rb"/Root\s+(\d{1,10})\s+(\d{1,5})\s+R", data)}
    if not starts or len(roots) != 1:
        return None
    start, root = starts[-1], roots.pop()
    size = max([n + 1 for n in seen] + [int(n) for n in re.findall(rb"/Size\s+(\d{1,10})", data)])
    out = bytearray(data if data.endswith(b"\n") else data + b"\n")
    offsets = {}
    for n, body in new.items():
        offsets[n] = len(out)
        out += b"%d 0 obj\n<</Length %d>>\nstream\n%s\nendstream\nendobj\n" % (n, len(body), body)
    xref = len(out)
    out += b"xref\n" + b"".join(b"%d 1\n%010d 00000 n \n" % (n, offsets[n]) for n in sorted(offsets))
    out += b"trailer\n<</Size %d /Root %d %d R /Prev %s>>\nstartxref\n%d\n%%%%EOF\n" % (size, *root, start, xref)
    return bytes(out)
