"""How documents relate to each other. Fixed rules only, no AI, and every relation carries its evidence.

Worked out when a person opens a document, from the register, its text copy and the search indexes. Nothing is
stored, so there is nothing to migrate or rebuild. The caller passes the collections the person may read, and
only those are looked at.
"""
import functools
import math
import re
from collections import Counter
from pathlib import PurePosixPath

from .common import ARABIC_DIGITS, ASCII_DIGITS, normalise_for_search
from .output import pages_from_markdown
from .register import SearchIndex

# Reference numbers: 7310/2026, No. (12) of 2019, 2021-05 in a file name, and the Arabic forms.
NUMBER = re.compile(r"(?<![\d/.-])(?:\(?(?P<n>\d{1,5})\)?\s*(?P<sep>[/_-]|of|لسنة|لعام)\s*\(?(?P<y>(?:19|20)\d\d)\)?"
                    r"|(?P<y2>(?:19|20)\d\d)\s*(?P<sep2>[/_-])\s*(?P<n2>\d{1,5}))(?!\d|[/.-]\d)", re.I)
KINDS = (("notice", "notice"), ("circular", "circular"), ("law", "law"), ("decree", "law"), ("resolution", "decision"),
         ("decision", "decision"), ("regulation", "regulation"), ("اشعار", "notice"), ("تعميم", "circular"),
         ("قانون", "law"), ("مرسوم", "law"), ("قرار", "decision"), ("نظام", "regulation"))
KIND_RE = re.compile("|".join(rf"\b{w}s?\b" if w.isascii() else w for w, _ in KINDS))
CUE_RE = re.compile(r"\b(?:no|nos|number|ref|reference)\b|رقم")
NOISE = {"copy", "final", "draft", "rev", "version", "signed", "no", "of", "the", "and", "new", "old", "page",
         "document", "image", "picture", "scanned", "untitled"}


def numbers(text, name=False):
    """(kind or None, number, year, start, end) of every reference number in a text or a file name.
    A bare 12/2021 is a month, so small numbers count only after a word such as Notice, Law or No."""
    for m in NUMBER.finditer(text.translate(ASCII_DIGITS)):
        n, y = int(m["n"] or m["n2"]), int(m["y"] or m["y2"])
        before = normalise_for_search(text[max(0, m.start() - 30):m.start()]).replace("_", " ")
        kinds = KIND_RE.findall(before)
        kind = next((k for w, k in KINDS if kinds and kinds[-1].rstrip("s") == w), None)
        slash = "/" in (m["sep"], m["sep2"])
        if n and (kind or CUE_RE.search(before) or (n > 12 and (name or slash))):
            yield kind, n, y, m.start(), m.end()


def same_number(a, b):
    return a[1:3] == b[1:3] and (a[0] is None or b[0] is None or a[0] == b[0])


def words(text):
    return re.findall(r"[^\W_]+", normalise_for_search(text))


@functools.lru_cache(maxsize=50_000)
def name_facts(rel_path):
    """(reference numbers, title as plain words, title without numbers, dates and version marks) of a file name."""
    stem = PurePosixPath(rel_path).stem
    w = words(stem)
    core = [x for x in w if not any(c.isdigit() for c in x) and x not in NOISE]
    title = " ".join(w)
    return (tuple(x[:3] for x in numbers(stem, name=True)),
            title if len(w) >= 3 and len(title) >= 14 else "",       # shorter names are ordinary words
            " ".join(core) if len(core) >= 2 or (core and len(core[0]) > 4 and not KIND_RE.search(core[0])) else "")


def excerpt(text, at, width=150):
    """The line around a position, shortened."""
    a, b = text.rfind("\n", 0, at) + 1, text.find("\n", at)
    line = text[a:b if b >= 0 else len(text)]
    cut = max(0, at - a - width // 2)
    part = line[cut:cut + width].strip()
    return ("... " if cut else "") + part + (" ..." if cut + width < len(line) else "")


class Finder:
    def __init__(self, state_dir, collections, reg):
        names = [c["name"] for c in collections]
        self.rows = {r["id"]: r for r in reg.con.execute(
            f"SELECT * FROM files WHERE collection IN ({','.join('?' * len(names))})"
            f" AND status NOT IN ('orphan','detached') ORDER BY rel_path", names)} if names else {}
        self.state, self.collections = state_dir, collections

    def open_indexes(self):
        for c in self.collections:
            con = SearchIndex(self.state, c["slug"], readonly=True).con
            if con is not None:
                yield con

    def match(self, query, limit):
        for con in self.open_indexes():
            for h in con.execute("SELECT file_id, page, original, norm FROM pages WHERE pages MATCH ? ORDER BY rank LIMIT ?",
                                 (query, limit)):
                if h["file_id"] in self.rows:
                    yield h

    def related(self, row, text):
        """[{kind, row, why, page, hit}], each document once, strongest relation first.
        kind: same, mentions, mentioned_by, edition, similar. page and hit say where the evidence is."""
        out, seen = [], {row["id"]}

        def add(kind, r, why, page=None, hit=""):
            if r["id"] not in seen:
                seen.add(r["id"])
                out.append({"kind": kind, "row": r, "why": why, "page": page, "hit": hit})

        others = [r for r in self.rows.values() if r["id"] != row["id"]]
        for r in others:
            if row["sha256"] and r["sha256"] == row["sha256"]:
                add("same", r, "The same file, byte for byte")

        pages = pages_from_markdown(text)
        mine, title, core = name_facts(row["rel_path"])
        by_number = {}
        for r in others:
            for x in name_facts(r["rel_path"])[0]:
                by_number.setdefault(x[1:], []).append((x, r))
        for n, t in pages:
            for ref in numbers(t):
                if any(same_number(ref, m) for m in mine):
                    continue
                for x, r in by_number.get(ref[1:3], ()):
                    if same_number(ref, x):
                        add("mentions", r, excerpt(t, ref[3]), n, t[ref[3]:ref[4]])
            flat = f" {' '.join(words(t))} "
            for r in others:
                name = name_facts(r["rel_path"])[1]
                if name and f" {name} " in flat:
                    add("mentions", r, "Named in full in this text", n)

        for _, n, y in mine:
            forms = {f"{n} {y}", f"{n} of {y}", f"{n} لسنه {y}", f"{n} لعام {y}", f"{y} {n}", f"({n}) {y}"}
            forms |= {f.translate(ARABIC_DIGITS) for f in forms}
            for h in self.match(" OR ".join(f'"{f}"' for f in sorted(forms)), 200):
                ref = next((x for x in numbers(h["original"]) if any(same_number(x, m) for m in mine)), None)
                r = self.rows[h["file_id"]]
                if ref and not any(same_number(ref, x) for x in name_facts(r["rel_path"])[0]):
                    add("mentioned_by", r, excerpt(h["original"], ref[3]), h["page"])
        if title:
            for h in self.match(f'"{title}"', 100):
                add("mentioned_by", self.rows[h["file_id"]], "Names this document in full", h["page"])

        if core:
            family = [r for r in others if name_facts(r["rel_path"])[2] == core]
            for r in sorted(family, key=lambda r: r["rel_path"], reverse=True)[:30]:
                add("edition", r, "Same title, other number, date or version")
        listed = {x["row"]["sha256"] for x in out}
        for r, shared in self.similar(row, pages):
            if r["sha256"] not in listed:          # a second copy of a document already listed says nothing new
                add("similar", r, ", ".join(shared))
        return out

    def similar(self, row, pages, limit=8):
        """Documents that share this one's most telling words. The words are returned as the reason."""
        tf = Counter(w for _, t in pages for w in words(t[:100_000]) if len(w) > 3 and not any(c.isdigit() for c in w))
        if not tf:
            return []
        df, size = Counter(), 0
        vocabulary = [w for w, _ in tf.most_common(3000)]
        for con in self.open_indexes():
            con.execute("PRAGMA temp_store=MEMORY")
            con.execute("CREATE VIRTUAL TABLE temp.vocab USING fts5vocab('main', 'pages', 'row')")
            size += con.execute("SELECT COUNT(*) FROM pages_docsize").fetchone()[0]
            for i in range(0, len(vocabulary), 500):
                part = vocabulary[i:i + 500]
                for v in con.execute(f"SELECT term, doc FROM temp.vocab WHERE term IN ({','.join('?' * len(part))})", part):
                    df[v["term"]] += v["doc"]
        # a word on only this document's pages links nothing, one on a third of all pages says nothing
        weight = {w: math.log(size / df[w]) for w in vocabulary if 1 < df[w] <= max(2, size / 3)}
        top = sorted(weight, key=lambda w: (1 + math.log(tf[w])) * weight[w], reverse=True)[:20]
        if len(top) < 4:
            return []
        found = {}
        for h in self.match(" OR ".join(f'"{w}"' for w in top), 200):
            if h["file_id"] != row["id"]:
                found.setdefault(h["file_id"], set()).update(set(words(h["norm"])) & set(top))
        full, out = sum(weight[w] for w in top), []
        for fid, shared in found.items():
            score = sum(weight[w] for w in shared) / full
            if len(shared) >= 4 and score >= 0.35:
                out.append((score, fid, sorted(shared, key=weight.get, reverse=True)[:5]))
        return [(self.rows[fid], shared) for _, fid, shared in sorted(out, reverse=True)[:limit]]

    def groups(self):
        """(identical files, same title) as lists of row lists, for the overview."""
        same, family = {}, {}
        for r in self.rows.values():
            if r["sha256"]:
                same.setdefault(r["sha256"], []).append(r)
            core = name_facts(r["rel_path"])[2]
            if core:
                family.setdefault(core, []).append(r)
        big = functools.partial(sorted, key=len, reverse=True)
        return (big(g for g in same.values() if len(g) > 1),
                big(g for g in family.values() if len({r["sha256"] or r["id"] for r in g}) > 1))
