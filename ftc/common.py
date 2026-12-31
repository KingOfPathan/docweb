"""Shared settings, paths and helpers for the Full Text Converter (ftc).

Target runtime: Debian 12 (bookworm), Python 3.11, standard library plus PyYAML.
"""
import datetime
import hashlib
import json
import logging
import os
import re
import signal
import sys
import unicodedata
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

VERSION = "1.17.1"
MARKER = 'processor: "ftc '            # present in the front matter of every file ftc writes
OUT_SUFFIX = " - Full Text.md"

# File types ftc converts, and types it registers as unsupported so they appear on the report.
SUPPORTED = {
    ".pdf": "pdf",
    ".docx": "pandoc", ".odt": "pandoc", ".rtf": "pandoc", ".html": "pandoc", ".htm": "pandoc",
    ".xlsx": "xlsx", ".xlsm": "xlsx", ".xls": "xls",
    ".pptx": "pptx",
    ".doc": "doc", ".ppt": "ppt",
    ".eml": "eml",
    ".png": "image", ".jpg": "image", ".jpeg": "image", ".tif": "image", ".tiff": "image", ".bmp": "image",
    ".webp": "image", ".gif": "image", ".jfif": "image", ".jp2": "image",
}
UNSUPPORTED = {".xlsb", ".msg", ".pages", ".numbers", ".key"}
# What a person may write for several endings at once. Any other ending stands for itself.
TYPE_GROUPS = {
    "word": (".docx", ".doc", ".odt", ".rtf"), "excel": (".xlsx", ".xlsm", ".xls"), "powerpoint": (".pptx", ".ppt"),
    "image": tuple(e for e, kind in SUPPORTED.items() if kind == "image"), "email": (".eml",),
    **dict.fromkeys(("jpg", "jpeg"), (".jpg", ".jpeg", ".jfif")), **dict.fromkeys(("tif", "tiff"), (".tif", ".tiff")),
    **dict.fromkeys(("html", "htm"), (".html", ".htm")),
}


def file_types(text):
    """What a person typed as file type -> (endings, words that are no type DocWeb reads). Nothing typed: no endings."""
    found, wrong = {}, []
    for word in dict.fromkeys(re.split(r"[\s,;]+", text.lower())):
        name = word.lstrip("*.")
        if name in TYPE_GROUPS or "." + name in SUPPORTED:
            found.update(dict.fromkeys(TYPE_GROUPS.get(name, ("." + name,))))
        elif word:
            wrong.append(word)
    return tuple(found), wrong

SKIP_DIRS = {".stfolder", ".stversions", ".zfs", "#recycle", "@eaDir", ".Trash-1000", "$RECYCLE.BIN",
             "System Volume Information", "_Retired", "_Reports"}
SKIP_FILE_PREFIXES = ("~$", ".~lock", ".ftc-tmp")

DEFAULTS = {
    "shares_root": "/shares",
    "library_root": "/library",
    "state_dir": "/state",
    "company": "",                # shown on the sign in page, in the menu and in the guide for AI tools
    "smb_host": "nas.local",
    "shares_host_root": "/mnt/tank",   # where the shares live on the NAS, for the mount lines shown on the Folders page
    "timezone": "UTC",
    "workers": 2,
    "scan_minutes": 15,
    "settle_seconds": 120,
    "ocr_window": "19:00-07:00",
    "ocr_daytime_max_pages": 5,
    "report_time": "07:00",
    "per_file_timeout": 600,
    "per_document_timeout": 7200,
    "max_attempts": 3,
    "max_file_mb": 300,
    "ocr": {"languages": "eng+ara", "dpi": 300, "min_chars": 40, "low_confidence": 70},
    # 1.0.1 safety settings
    "require_mounts": True,       # a collection folder must sit on a mounted share or folder, never the bare container
    "orphan_beside": "retire",    # retire | keep: what happens to a generated beside copy when its source is deleted
    "retire_guard_min": 10,       # if more than this many sources vanish in one scan ...
    "retire_guard_ratio": 0.2,    # ... and more than this share of the collection, nothing is retired until an admin allows it
    "retire_guard_max": 25,       # more than this many are always held, however large the collection is
    "max_unzipped_mb": 500,       # Office files (zip based) that expand beyond this are refused
    "health_max_age_minutes": 15, # worker heartbeat older than this is reported unhealthy
    "collections": [],
}

# states of a document, as groups
WAITING = ("queued", "queued_force", "retry", "deferred")
PROBLEMS = ("failed", "encrypted", "corrupt", "unsupported", "too_large")
READY = ("success", "success_with_warnings", "skipped_existing")

RESERVED_NAMES = {"_retired", "_reports", "readme-for-ai.md", "_catalog.md", ".", ".."}
WINDOWS_BAD = set('<>:"|?*')


class ConfigError(ValueError):
    pass

log = logging.getLogger("ftc")


def setup_logging(state_dir):
    logs = Path(state_dir) / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    root = logging.getLogger("ftc")
    if root.handlers:
        return
    root.setLevel(logging.INFO)
    fh = logging.FileHandler(logs / f"ftc-{datetime.date.today():%Y-%m}.log", encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root.addHandler(fh)
    root.addHandler(sh)


def setup_dir():
    """The Docker volume of an app installed with an unedited install.yaml, or None for all other installations."""
    return Path(os.environ["FTC_SETUP"]) if os.environ.get("FTC_SETUP") else None


def host_root():
    """/mnt of the NAS inside the containers."""
    return Path(os.environ.get("FTC_HOST", "/host"))


def host_path(nas_path):
    return host_root() / nas_path.removeprefix("/mnt/")


def read_place():
    """The settings folder chosen on the setup page, as a path of the NAS. None before that."""
    try:
        return json.loads((setup_dir() / "place.json").read_text("utf-8"))["state"]
    except FileNotFoundError:
        return None


LIBRARY_MARK = ".docweb-library"      # tells the Text Library from the empty folder of a locked dataset


def library_ready(cfg):
    return not setup_dir() or (Path(cfg["library_root"]) / LIBRARY_MARK).is_file()


def config_path():
    if setup_dir():
        place = read_place()
        return (host_path(place) if place else setup_dir() / "none") / "config/ftc.yaml"
    return Path(os.environ.get("FTC_CONFIG", "/state/config/ftc.yaml"))


def _check_settings(cfg):
    def reject(name, value, allowed):
        raise SystemExit(f"{name} is {value!r}. Use {allowed}.")

    ocr = cfg["ocr"]
    if not isinstance(ocr, dict):
        reject("ocr", ocr, "a mapping of OCR settings")

    def integer(name, minimum, maximum=None):
        value = ocr[name[4:]] if name.startswith("ocr.") else cfg[name]
        if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
            bounds = f"from {minimum} to {maximum}" if maximum is not None else f"of {minimum} or more"
            reject(name, value, f"a whole number {bounds}")

    integer("workers", 1, 8)
    integer("per_file_timeout", 10, 7200)
    integer("per_document_timeout", 60, 86400)
    integer("ocr.dpi", 100, 600)
    integer("ocr.min_chars", 0, 10000)
    integer("ocr.low_confidence", 0, 100)
    for name in ("ocr_daytime_max_pages", "settle_seconds", "retire_guard_min", "retire_guard_max"):
        integer(name, 0)
    for name in ("scan_minutes", "max_attempts", "max_unzipped_mb", "health_max_age_minutes"):
        integer(name, 1)

    size = cfg["max_file_mb"]
    if type(size) not in (int, float) or not 0 < size <= 2000:
        reject("max_file_mb", size, "a number above 0 and at most 2000")
    ratio = cfg["retire_guard_ratio"]
    if type(ratio) not in (int, float) or not 0 <= ratio < float("inf"):
        reject("retire_guard_ratio", ratio, "a finite number of 0 or more")
    if type(cfg["require_mounts"]) is not bool:
        reject("require_mounts", cfg["require_mounts"], "true or false without quotes")
    languages = ocr["languages"]
    if not isinstance(languages, str) or not re.fullmatch(r"[a-zA-Z]+(?:[+][a-zA-Z]+)*", languages):
        reject("ocr.languages", languages, "language codes in letters joined by +, such as eng+ara")
    zone = cfg["timezone"]
    try:
        if not isinstance(zone, str):
            raise TypeError
        ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError, TypeError, OSError):
        reject("timezone", zone, "a known time zone such as Europe/London")


def load_config(path=None):
    path = Path(path) if path else config_path()
    cfg = json.loads(json.dumps(DEFAULTS))
    if path.exists():
        with open(path, encoding="utf-8") as fh:
            user = yaml.safe_load(fh)
        if user is None:
            user = {}
        if not isinstance(user, dict):
            raise SystemExit(f"Settings file contains {user!r}. Use a mapping of setting names to values.")
        for k, v in user.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    _check_settings(cfg)
    cfg["company"] = " ".join(str(cfg.get("company") or "").split())[:60]
    cols, messages = validate_collections(cfg.get("collections") or [])
    cfg["collections"] = cols
    cfg["config_errors"] = config_errors(messages)
    cfg["config_notices"] = [m for m in messages if m.startswith("notice:")]
    return cfg


def clean_path(raw):
    path = str(raw).strip().replace("\\", "/")
    if path.startswith("/") or re.match(r"^[A-Za-z]:", path):
        raise ConfigError(f"path must be relative to the shares, not absolute: {path}")
    parts = [x for x in path.split("/") if x != ""]
    if not parts or any(x in (".", "..") for x in parts) or any(ord(ch) < 32 for ch in path):
        raise ConfigError(f"invalid path: {path!r}")
    return "/".join(parts)


def _check_name(name, what="collection name"):
    if (not name or len(name) > 100 or name.casefold() in RESERVED_NAMES or name.startswith(("_", "."))
            or any(ch in WINDOWS_BAD or ch in "/\\" or ord(ch) < 32 for ch in name) or name.endswith((".", " "))):
        raise ConfigError(f"invalid {what}: {name!r} (no slashes, no <>:\"|?*, not starting with _ or .)")


def normalise_collection(c):
    """Clean one collection entry. Raises ConfigError if a name or path is unsafe.

    A collection is one logical group (its name is the top folder in the Text Library) with one or
    more source folders (FTC-F26). With one folder, register paths are relative to that folder, as in
    1.0.0. With several folders, each folder has a label (by default its last folder name) and
    register paths start with that label, so files in different folders never share an identity."""
    if not isinstance(c, dict):
        raise ConfigError("collection entry is not a mapping")
    c = dict(c)
    raw = c.get("paths")
    if raw is None:
        raw = [c["path"]] if c.get("path") else []
    if isinstance(raw, (str, dict)):
        raw = [raw]
    if not raw:
        raise ConfigError("collection without a path")
    sources = []
    for item in raw:
        if isinstance(item, dict):
            path, label = clean_path(item.get("path", "")), item.get("label")
        else:
            path, label = clean_path(item), None
        label = str(label).strip() if label else path.split("/")[-1]
        _check_name(label, "folder label")
        sources.append({"path": path, "label": label})
    name = str(c.get("name") or sources[0]["path"].split("/")[-1]).strip()
    _check_name(name)
    c["name"] = unicodedata.normalize("NFC", name)
    c["sources"] = sources
    c["labelled"] = bool(c.get("labelled")) or len(sources) > 1
    c["path"] = sources[0]["path"]
    c.pop("paths", None)
    c["beside"] = bool(c.get("beside", True))
    c["library"] = bool(c.get("library", True))
    c["library_at"] = clean_path(c["library_at"]) if c.get("library_at") else ""     # "" is the Text Library
    c["exclude"] = [str(x) for x in (c.get("exclude") or [])]
    c["slug"] = slugify(name)
    labels, paths = set(), set()
    for s_ in sources:
        if s_["label"].casefold() in labels:
            raise ConfigError(f"collection {name!r}: two folders share the label {s_['label']!r}. "
                              "Give one of them a different label.")
        if s_["path"].casefold() in paths:
            raise ConfigError(f"collection {name!r}: folder listed twice: {s_['path']}")
        labels.add(s_["label"].casefold())
        paths.add(s_["path"].casefold())
    return c


def validate_collections(raw):
    """Return (valid collections, list of messages).

    Entries with the same name (letter case ignored) are merged into one collection with several
    source folders, because the name is what identifies the collection (FTC-F25, F28). A merge is
    reported as a notice. Different names that would share a search database id are refused."""
    merged, order, notices = {}, [], []
    for c in raw:
        if not isinstance(c, dict):
            notices.append("collection entry is not a mapping")
            continue
        key = unicodedata.normalize("NFKC", str(c.get("name") or str(c.get("path") or "").rstrip("/").split("/")[-1])
                                    ).strip().casefold()
        if key in merged:
            first = merged[key]
            items = list(first.get("paths") or ([first["path"]] if first.get("path") else []))
            more = c.get("paths") or ([c["path"]] if c.get("path") else [])
            items += more if isinstance(more, list) else [more]
            first["paths"] = items
            first.pop("path", None)
            notices.append(f"notice: entries named {c.get('name')!r} were merged into one collection with "
                           f"{len(items)} folders")
        else:
            merged[key] = dict(c)
            order.append(key)
    out, slugs = [], set()
    for key in order:
        try:
            n = normalise_collection(merged[key])
        except (ConfigError, KeyError) as e:
            notices.append(str(e))
            continue
        if n["slug"] in slugs:
            notices.append(f"collection name {n['name']!r} is too similar to another name (same search id)")
            continue
        slugs.add(n["slug"])
        out.append(n)
    for c in [c for c in out if c["library_at"]]:
        why = library_clash(c, out)
        if why:
            notices.append(f"collection {c['name']!r}: {why}")
            out.remove(c)
    return out, notices


def library_clash(coll, cols):
    """Why the text copies of a collection must not be kept in its library_at, or None. Copies among documents
    would be taken for copies beside the originals."""
    at = coll["library_at"].casefold() + "/"
    own = f"{at}{coll['name'].casefold()}/"
    for c in cols:
        for s_ in c["sources"]:
            src = s_["path"].casefold() + "/"
            if at.startswith(src) or own.startswith(src) or src.startswith(own):
                return (f"the text copies cannot be kept in {coll['library_at']}, because they would lie among the documents"
                        f" of {c['name']} ({s_['path']}). Choose a folder outside it")
    return None


def library_root(cfg, at):
    """Folder that holds the library copies: the Text Library, or a folder of the shares chosen for a collection."""
    return Path(cfg["shares_root"]) / at if at else Path(cfg["library_root"])


def library_places(cfg, reg, name):
    """Where the library copies of a collection are: the place in use first, then places of a move that was
    interrupted, then earlier places, which still hold their _Retired copies."""
    ats = [reg.get_state(f"library_at:{name}") or ""] + [
        at for key in ("library_moving", "library_past") for at in reg.get_state(f"{key}:{name}") or []]
    return [library_root(cfg, at) for at in ats]


def config_errors(messages):
    return [m for m in messages if not m.startswith("notice:")]


def rel_for_share_rel(coll, share_rel):
    """Register path of a file given its path from the shares root, or None if it is outside
    every folder of the collection."""
    for s_ in coll["sources"]:
        prefix = s_["path"] + "/"
        if share_rel.startswith(prefix):
            rest = share_rel[len(prefix):]
            return f"{s_['label']}/{rest}" if coll["labelled"] else rest
    return None


def source_for_rel(coll, rel):
    """(source, path inside that source folder) for a register path, or (None, None)."""
    if not coll["labelled"]:
        return coll["sources"][0], rel
    label, _, rest = rel.partition("/")
    for s_ in coll["sources"]:
        if s_["label"] == label and rest:
            return s_, rest
    return None, None


def expected_share_rel(coll, rel):
    s_, rest = source_for_rel(coll, rel)
    return f"{s_['path']}/{rest}" if s_ else None


def slugify(text):
    """File-safe id for a collection's search database. Names with non-ASCII letters (for example
    Arabic) get a short hash so that different names never share a database. ASCII names keep the
    1.0.0 slug, so existing search databases stay valid."""
    s = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()
    if any(ch.isalnum() and ord(ch) > 127 for ch in text) or not s:
        s = (s + "-" if s else "c-") + hashlib.sha256(text.encode("utf-8")).hexdigest()[:10]
    return s


def contained(path, root):
    """True if path (after resolving symlinks) is inside root (also resolved)."""
    try:
        p = os.path.realpath(path)
        r = os.path.realpath(root)
    except (OSError, ValueError):
        return False
    return p == r or p.startswith(r.rstrip(os.sep) + os.sep)


def exists_exact(path):
    """Exists with exactly this letter case (case-insensitive file systems answer yes for any case)."""
    path = Path(path)
    try:
        return path.name in os.listdir(path.parent)
    except FileNotFoundError:
        return False


def on_mount(path, stop):
    """True if path, or a folder between it and stop, is a mount point. Also stop itself, when a whole pool is shared."""
    p = Path(os.path.realpath(path))
    stop = Path(os.path.realpath(stop))
    host = Path(os.path.realpath(host_root())) if setup_dir() else None
    if host and (stop == host or host in stop.parents):      # only pools count, /mnt itself holds none of the data
        while p != host and host in p.parents:
            if os.path.ismount(p) or (os.environ.get("FTC_TEST_MOUNTS") and p.parent == host):
                return True
            p = p.parent
        return False
    while p != stop and stop in p.parents:
        if os.path.ismount(p):
            return True
        p = p.parent
    return p == stop and os.path.ismount(stop)


def folder_id(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_dev, st.st_ino


def own_ids(cfg):
    """DocWeb's own folders. With a whole pool shared they are also seen among the documents, under another path."""
    state = Path(cfg["state_dir"])
    return {folder_id(p) for p in (cfg["library_root"], state, state / "config")} - {None}


def is_own(path, own):
    """The web container has only the folders inside the state folder, so that one is known by its config folder."""
    return folder_id(path) in own or folder_id(os.path.join(path, "config")) in own


def inside_own(path, root, own):
    """True if path is one of DocWeb's own folders or lies in one."""
    p, root = Path(os.path.realpath(path)), Path(os.path.realpath(root))
    while p != root and root in p.parents:
        if is_own(p, own):
            return True
        p = p.parent
    return False


def save_config(cfg, path=None):
    """Write the config with a timestamped backup of the previous file (audit trail)."""
    path = Path(path) if path else config_path()
    if path.exists():
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = path.with_name(f"{path.name}.{stamp}.bak")
        backup.write_bytes(path.read_bytes())
    data = {k: v for k, v in cfg.items() if k != "collections"}
    data.pop("config_errors", None)
    data.pop("config_notices", None)
    data["collections"] = [collection_for_yaml(c) for c in cfg["collections"]]
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        yaml.safe_dump(data, fh, sort_keys=False, allow_unicode=True)
    os.replace(tmp, path)


def collection_for_yaml(c):
    """Settings-file form of a collection: 'path' for one folder, 'paths' for several."""
    out = {"name": c["name"]}
    srcs = c.get("sources") or [{"path": c["path"], "label": c["path"].split("/")[-1]}]
    if len(srcs) == 1 and not c.get("labelled"):
        out["path"] = srcs[0]["path"]
    else:
        out["paths"] = [s_["path"] if s_["label"] == s_["path"].split("/")[-1] else dict(s_) for s_ in srcs]
        if len(srcs) == 1:
            out["labelled"] = True
    for k in ("beside", "library", "exclude"):
        if k in c:
            out[k] = c[k]
    if c.get("library_at"):
        out["library_at"] = c["library_at"]
    return out


def stop_cleanly():
    """Leave at once when the container is stopped or removed. Without this, Docker kills the program after
    10 seconds, and a half written hidden file could stay in a folder with documents."""
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))


def now():
    return datetime.datetime.now().astimezone()


def iso(ts=None):
    if ts is None:
        return now().isoformat(timespec="seconds")
    return datetime.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


class UnsafeFile(OSError):
    """A document path points to a link or a special file."""


def open_regular(path):
    """Walk from the filesystem root without following links, even in parent folders."""
    import stat
    parts = Path(path).absolute().parts
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_PATH
    parent = os.open("/", flags)
    try:
        for part in parts[1:-1]:
            child = os.open(part, flags, dir_fd=parent)
            os.close(parent)
            parent = child
        name = parts[-1]
        if not stat.S_ISREG(os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode):
            raise UnsafeFile(f"Not a regular file: {path}")
        fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_NOCTTY, dir_fd=parent)
    finally:
        os.close(parent)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise UnsafeFile(f"Not a regular file: {path}")
    return os.fdopen(fd, "rb")


def regular_bytes(path):
    with open_regular(path) as stream:
        return stream.read()


def sha256_file(path, bufsize=1 << 20, *, expected=None, progress=None):
    h = hashlib.sha256()
    with open_regular(path) as fh:
        before = os.fstat(fh.fileno())
        if expected is not None and (not os.path.samestat(before, expected) or before.st_size != expected.st_size
                                     or before.st_mtime_ns != expected.st_mtime_ns):
            raise OSError(f"File changed before hashing: {path}")
        while True:
            b = fh.read(bufsize)
            if not b:
                break
            h.update(b)
            if progress:
                progress()
        after = os.fstat(fh.fileno())
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise OSError(f"File changed while hashing: {path}")
    return h.hexdigest()


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def in_window(window, when=None):
    """True if the current local time is inside a window such as '19:00-07:00'."""
    when = when or now()
    start, end = window.split("-")
    s = datetime.time.fromisoformat(start.strip())
    e = datetime.time.fromisoformat(end.strip())
    t = when.time()
    return (s <= t < e) if s < e else (t >= s or t < e)


# ---------- text helpers ----------

ARABIC_RE = re.compile(r"[؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿]")
LATIN_RE = re.compile(r"[A-Za-z]")
HARAKAT_RE = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭـ]")


def count_arabic(text):
    return len(ARABIC_RE.findall(text))


def count_latin(text):
    return len(LATIN_RE.findall(text))


ARABIC_DIGITS = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")
ASCII_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def is_text(name):
    """False for a file name whose bytes are not valid UTF-8 (old zip tools and scanners make them)."""
    try:
        name.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


def normalise_for_search(text):
    """Search form: NFKC, lower case, Arabic letter variants unified, diacritics and tatweel removed."""
    t = unicodedata.normalize("NFKC", text).lower()
    t = HARAKAT_RE.sub("", t)
    t = re.sub("[آأإٱ]", "ا", t)   # alef variants
    t = t.replace("ى", "ي")                        # alef maqsura to yaa
    t = t.replace("ة", "ه")                        # taa marbuta to haa
    return t


def smb_path(cfg, share_rel):
    """\\\\host\\Share\\rest for a path relative to the shares root."""
    return "\\\\" + cfg["smb_host"] + "\\" + share_rel.replace("/", "\\")


def yaml_str(s):
    """A double-quoted YAML scalar."""
    return json.dumps(str(s), ensure_ascii=False)
