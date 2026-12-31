"""Markdown rendering and safe writing of Full Text copies, catalogs and the AI guide."""
import datetime
import hashlib
import json
import os
import re
import secrets
import shutil
from pathlib import Path

from .common import open_regular, regular_bytes
from .common import LIBRARY_MARK, MARKER, OUT_SUFFIX, VERSION, contained, iso, library_places, library_ready, sha256_file, smb_path, yaml_str

MAX_NAME_BYTES = 240          # ZFS and SMB allow 255 bytes per name; keep room for retirement suffixes


class UnsafePath(Exception):
    pass


class LibraryAway(UnsafePath):
    """The Text Library is not there now, for example its pool is locked. The document waits, it has not failed."""


LIBRARY = None                # with the setup page: the Text Library, set by the worker. See check_library


def check_library(root):
    """Every write into the Text Library and every move into its _Retired passes here, right before it happens."""
    if LIBRARY and Path(root).is_relative_to(LIBRARY) and not (LIBRARY / LIBRARY_MARK).is_file():
        raise LibraryAway("the Text Library is not there now. Nothing was written or moved")


def output_name(src: Path, siblings_same_stem: bool, disambiguate: str = ""):
    """'<name> - Full Text.md'. If two convertible files share a name, the extension is kept.
    disambiguate adds a short tag when another document already owns the plain name.
    Names too long for the file system are shortened with a stable hash."""
    stem = src.name if siblings_same_stem else src.stem
    if disambiguate:
        stem = f"{stem} [{disambiguate}]"
    name = stem + OUT_SUFFIX
    if len(name.encode("utf-8")) > MAX_NAME_BYTES:
        tag = " [" + hashlib.sha256(src.name.encode("utf-8")).hexdigest()[:8] + "]"
        room = MAX_NAME_BYTES - len((tag + OUT_SUFFIX).encode("utf-8"))
        short = stem.encode("utf-8")[:room].decode("utf-8", "ignore").rstrip()
        name = short + tag + OUT_SUFFIX
    return name


def check_target(path: Path, root):
    """Refuse any write, move or retirement outside its permitted root (symlinks resolved)."""
    check_library(root)
    if not contained(path.parent if not path.exists() else path, root) or path.is_symlink():
        raise UnsafePath(f"refused: {path} is outside {root} or is a symbolic link")


def render(cfg, coll, src_share_rel, src_path: Path, sha, size, mtime, result, status, tools):
    unit = result.get("unit", "Page")
    lines = ["---"]
    meta = [
        ("source_file", yaml_str(src_path.name)),
        ("source_folder", yaml_str(str(Path(src_share_rel).parent).replace("\\", "/"))),
        ("source_smb_path", yaml_str(smb_path(cfg, src_share_rel))),
        ("collection", yaml_str(coll["name"])),
        ("source_sha256", yaml_str(sha)),
        ("source_size_bytes", str(size)),
        ("source_modified", yaml_str(iso(mtime))),
        ("processed_at", yaml_str(iso())),
        ("processor", yaml_str(f"ftc {VERSION}")),
        ("extraction", yaml_str(result["engine"] + "; " + ", ".join(f"{k} {v}" for k, v in tools.items()))),
        ("page_count", str(result["page_count"]) if result["page_count"] is not None else "null"),
        ("ocr_pages", "[" + ", ".join(str(p) for p in result["ocr_pages"]) + "]"),
        ("languages", "[" + ", ".join(result["languages"]) + "]"),
        ("status", yaml_str(status)),
        ("warnings", "[" + ", ".join(yaml_str(w) for w in result["warnings"]) + "]"),
        ("authority", yaml_str("The source file is authoritative. This copy is for search and reading only.")),
    ]
    lines += [f"{k}: {v}" for k, v in meta]
    lines.append("---")
    lines.append("")
    lines.append(f"# {src_path.stem} - Full Text")
    lines.append("")
    total = result["page_count"]
    for p in result["pages"]:
        if p["n"] is not None:
            lines.append(f"### {unit} {p['n']} of {total}")
        else:
            lines.append("### Content")
        if p["flags"]:
            lines.append("")
            lines.append("<!-- " + "; ".join(p["flags"]).replace("--", "-") + " -->")
        lines.append("")
        lines.append(p["body"] if p["body"].strip() else "_(no text on this page)_")
        lines.append("")
    text = "\n".join(lines).rstrip() + "\n"
    # the processor line must start exactly with MARKER so ftc can recognise its own files
    assert MARKER in text
    return text.encode("utf-8")


def marked(head):
    header = FM_RE.match(head.replace("\r\n", "\n"))
    if not header:
        return False
    fields = [line for line in header[1].splitlines() if line.startswith("processor:")]
    return len(fields) == 1 and re.fullmatch(re.escape(MARKER) + r'[^"]+"', fields[0]) is not None


def is_ftc_file(path: Path):
    try:
        with open_regular(path) as fh:
            head = fh.read(65536).decode("utf-8", "replace")
        return marked(head)
    except OSError:
        return False


def claim(path):
    hidden = path.with_name(".ftc-tmp-" + secrets.token_hex(16))
    os.rename(path, hidden)
    return hidden


def publish(src, dst):
    # Fail closed on filesystems without hard links.
    os.link(src, dst, follow_symlinks=False)


def install(tmp, path, expected, save):
    old = None
    if expected or save:
        try:
            old = claim(path)
        except FileNotFoundError:
            pass
    try:
        if old and (not expected or sha256_file(old) != expected):
            if not save:
                raise UnsafePath(f"Unexpected file at {path}")
            save(old)
            old = None
        publish(tmp, path)
        if old:
            if sha256_file(old) == expected:
                old.unlink()
            elif save:
                save(old)
            else:
                raise UnsafePath(f"Changed file kept at {old}")
    except BaseException:
        if old and old.exists() and not os.path.lexists(path):
            publish(old, path)
            old.unlink()
        raise


def atomic_write(path: Path, data: bytes, root=None, expected=None, save=None):
    """Write a complete temporary file, then publish only into an empty name.
    The temporary file is created exclusively, so it can never overwrite or follow an existing file.
    If root is given, the target must resolve inside it."""
    if root is not None:
        check_target(path, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    if root is not None:
        check_target(path, root)
    tmp = path.with_name(f".ftc-tmp-{os.getpid()}-{secrets.token_hex(4)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o664)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if path.is_symlink():
            raise UnsafePath(f"refused: target {path} is a symbolic link")
        install(tmp, path, expected, save)
        os.unlink(tmp)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def safe_move(src: Path, dst: Path, root_src, root_dst, replace=False, expected=None, save=None):
    check_target(src, root_src)
    check_target(dst, root_dst)
    with open_regular(src):
        pass
    dst.parent.mkdir(parents=True, exist_ok=True)
    same = os.path.lexists(dst) and os.path.samefile(src, dst)
    if not replace and os.path.lexists(dst) and not same:
        raise UnsafePath(f"a file is already at {dst}, not overwritten")
    if same and src == dst:
        return
    hidden = claim(src) if same else None
    try:
        try:
            install(hidden or src, dst, expected if replace else None, save)
        except OSError as e:
            if e.errno != 18:  # EXDEV
                raise
            data = regular_bytes(src)
            atomic_write(dst, data, root_dst, expected, save)
            digest = hashlib.sha256(data).hexdigest()
            if sha256_file(dst) != digest:
                raise OSError(f"copy verification failed for {dst}")
            hidden = claim(src)
            if sha256_file(hidden) != digest or sha256_file(dst) != digest:
                raise OSError(f"file changed during move from {src}")
        else:
            hidden = hidden or claim(src)
            if not os.path.samefile(hidden, dst):
                raise OSError(f"file changed during move from {src}")
        hidden.unlink()
    except BaseException:
        if hidden and not os.path.lexists(src):
            publish(hidden, src)
            hidden.unlink()
        raise


FM_RE = re.compile(r"\A---\n(.*?)\n---\n", re.S)


def read_front_matter(text):
    """Return {key: raw value string} from an ftc front matter, or {} if there is none."""
    m = FM_RE.match(text)
    if not m:
        return {}
    out = {}
    for line in m.group(1).splitlines():
        if ":" in line and not line.startswith(" "):
            k, v = line.split(":", 1)
            out[k.strip()] = v.strip()
    return out


def fm_value(raw):
    try:
        return json.loads(raw)
    except Exception:
        return raw


def rewrite_location(data: bytes, cfg, coll, share_rel, src_path: Path, size, mtime):
    """Update the location fields of an ftc copy after its source moved or was renamed.
    The extracted text, source hash and original processing time are kept. A relocated_at line
    records when the header was updated. Returns new bytes, or None if this is not an ftc copy."""
    text = data.decode("utf-8")
    m = FM_RE.match(text)
    if not m or not marked(m.group(0)):
        return None
    new = {
        "source_file": yaml_str(src_path.name),
        "source_folder": yaml_str(str(Path(share_rel).parent).replace("\\", "/")),
        "source_smb_path": yaml_str(smb_path(cfg, share_rel)),
        "collection": yaml_str(coll["name"]),
        "source_size_bytes": str(size),
        "source_modified": yaml_str(iso(mtime)),
        "relocated_at": yaml_str(iso()),
    }
    lines, seen = [], set()
    for line in m.group(1).splitlines():
        key = line.split(":", 1)[0].strip() if ":" in line and not line.startswith(" ") else None
        if key in new:
            lines.append(f"{key}: {new[key]}")
            seen.add(key)
        else:
            lines.append(line)
        if key == "processed_at" and "relocated_at" not in seen and not any(l.startswith("relocated_at:") for l in m.group(1).splitlines()):
            lines.append(f"relocated_at: {new['relocated_at']}")
            seen.add("relocated_at")
    for k, v in new.items():
        if k not in seen:
            lines.append(f"{k}: {v}")
    body = text[m.end():]
    body = re.sub(r"\A(\n*)# .*? - Full Text\n", lambda mm: f"{mm.group(1)}# {src_path.stem} - Full Text\n", body, count=1)
    return ("---\n" + "\n".join(lines) + "\n---\n" + body).encode("utf-8")


def location_issues(text, cfg, row):
    """Compare the location fields of an ftc copy with the register. Returns a list of issues."""
    fm = read_front_matter(text)
    if not fm:
        return ["front matter missing"]
    expect = {
        "source_file": Path(row["share_rel"]).name,
        "source_folder": str(Path(row["share_rel"]).parent).replace("\\", "/"),
        "source_smb_path": smb_path(cfg, row["share_rel"]),
        "collection": row["collection"],
        "source_sha256": row["sha256"],
    }
    issues = []
    for k, v in expect.items():
        got = fm_value(fm.get(k, ""))
        if got != v:
            issues.append(f"stale {k}: copy says {got!r}, source is {v!r}")
    return issues


def pages_from_markdown(text):
    """Split an existing Full Text copy (ftc or manual) into (page, text) for the search index."""
    body = re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S)
    parts = re.split(r"^(?:#{2,4} (?:Page|Slide) (\d+)(?: of \d+)?|--- Page (\d+) ---)\s*$", body, flags=re.M)
    if len(parts) == 1:
        return [(None, body)]
    out = []
    if parts[0].strip():
        out.append((None, parts[0]))
    for i in range(1, len(parts), 3):
        n = parts[i] or parts[i + 1]
        out.append((int(n), parts[i + 2] if i + 2 < len(parts) else ""))
    return out


def retire(library_root: Path, library_rel: str):
    """Move a library copy to _Retired/<date>/... Never deletes."""
    check_library(library_root)            # an empty folder of a locked pool does not mean that the copy is gone
    src = library_root / library_rel
    if not src.exists() or library_rel.startswith("_Retired/"):
        return library_rel if src.exists() else None
    dst = unused(library_root / "_Retired" / datetime.date.today().isoformat() / library_rel)
    safe_move(src, dst, library_root, library_root / "_Retired")
    return dst.relative_to(library_root).as_posix()


def unused(dst: Path):
    """The same path, or with a number if something is already there. Keeps the name short enough for the file system."""
    stem, n, tag = dst.stem, 1, ""
    while True:
        room = 255 - len((tag + dst.suffix).encode("utf-8"))
        p = dst.with_name(stem.encode("utf-8")[:room].decode("utf-8", "ignore") + tag + dst.suffix)
        if not os.path.lexists(p):
            return p
        n += 1
        tag = f" ({n})"


def retire_file(library_root: Path, path: Path, root, coll_name, rel_parent, label, original=None):
    """Move a text copy into the library's _Retired folder under '(label) name': a generated beside copy whose
    source was deleted, or a version a person wrote that is about to be replaced."""
    dst = unused(library_root / "_Retired" / datetime.date.today().isoformat() / coll_name / rel_parent / f"({label}) {original or path.name}")
    safe_move(path, dst, root, library_root / "_Retired")
    return dst.relative_to(library_root).as_posix()


def support_owned(path, heading):
    expected = heading.encode("utf-8")
    with open_regular(path) as stream:
        return stream.readline(len(expected) + 3).removesuffix(b"\n").removesuffix(b"\r") == expected


def write_support(path, data, root):
    check_target(path, root)
    heading = data[:data.index(b"\n")].decode("utf-8")
    try:
        expected = sha256_file(path)
        owned = support_owned(path, heading)
    except FileNotFoundError:
        owned, expected = True, None
    save = lambda p: retire_file(Path(root), p, root, "_Support", "", "saved", path.name)
    if not owned:
        save(path)
        expected = None
    atomic_write(path, data, root, expected, save)


def write_catalog(cfg, reg, coll):
    base = library_places(cfg, reg, coll["name"])[0]
    root = base / coll["name"]
    rows = reg.files(collection=coll["name"])
    lines = [
        f"# Catalog: {coll['name']}",
        "",
        f"Generated {iso()} by DocWeb {VERSION}. Source folders: "
        + ", ".join(f"`{smb_path(cfg, x['path'])}`" for x in coll.get("sources") or [{"path": coll["path"]}]) + ".",
        "",
        "One row per source document. Open the text copy first. Open the original (SMB link) only to verify or quote.",
        "",
        "| Text copy | Pages | Status | Source modified | Original |",
        "|---|---|---|---|---|",
    ]
    for r in rows:
        if r["status"] in ("orphan",):
            continue
        name = Path(r["rel_path"]).name.replace("|", "\\|")
        if r["library_path"]:
            rel = os.path.relpath(base / r["library_path"], root).replace("\\", "/")
            link = f"[{name}](<{rel}>)"
        else:
            link = name
        mod = iso(r["mtime"])[:10] if r["mtime"] else ""
        lines.append(f"| {link} | {r['pages'] or ''} | {r['status']} | {mod} | `{smb_path(cfg, r['share_rel'])}` |")
    write_support(root / "_CATALOG.md", ("\n".join(lines) + "\n").encode("utf-8"), base)


README_FOR_AI = """# README for AI tools (Claude, Codex, local models)

This folder is the **Text Library** {company}, made by DocWeb.
It holds plain-text markdown copies of source documents that live on the NAS shares. It is
maintained automatically. Do not edit files here: edits are detected and reported.

## Layout

- One top folder per collection: {collections}.
- Below each, the same subfolders as the source. Each document has one file named
  `<original name> - Full Text.md`.
- `<collection>/_CATALOG.md` lists every document with page count, status and the SMB path of
  the original. Read the catalog first, then open only the copies you need.
- `_Retired/<date>/` holds copies whose source was deleted. `_Reports/` holds daily reports.

## Each copy

- Starts with a YAML header: source file, SMB path, SHA-256 of the source, processing date,
  engine, OCR pages, languages, status and warnings.
- Text is split by `### Page N of M`, matching the page numbers of the original, so cite pages.
- Bilingual pages are split under `#### English` and `#### Arabic` where the layout allowed it.
- Some copies were made earlier by hand and have a table header instead of YAML. Treat them the
  same way.

## Rules

1. The original file is authoritative. Quote the original when it matters, and check any OCR page
   (listed in `ocr_pages`) before relying on exact wording.
2. Search before reading: use grep or ripgrep across `*- Full Text.md` for terms, reference numbers
   or clause references, then read only the matching pages.
3. A status of `success_with_warnings` means some pages need care. The warnings say which.

Generated {when} by DocWeb {version}.
"""


def write_readme(cfg):
    if not library_ready(cfg):
        return
    root = Path(cfg["library_root"])
    names = ", ".join(f"`{c['name']}`" + (f" (kept in `{smb_path(cfg, c['library_at'])}`)" if c["library_at"] else "")
                      for c in cfg["collections"]) or "(none configured yet)"
    text = README_FOR_AI.format(company="of " + cfg["company"] if cfg["company"] else "of this office", collections=names, when=iso(), version=VERSION)
    write_support(root / "README-for-AI.md", text.encode("utf-8"), root)
