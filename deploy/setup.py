#!/usr/bin/env python3
"""Asks a few questions and writes the two files DocWeb needs: config/compose.yaml and config/ftc.yaml.

    python3 deploy/setup.py                     asks for everything
    python3 deploy/setup.py --company "..."     asks only for what is missing
    python3 deploy/setup.py --check             looks only whether this machine has what DocWeb needs
    python3 deploy/setup.py --help              every option, for use without questions

Changes nothing else. Files that exist are never overwritten. Python standard library only.
"""
import argparse
import ipaddress
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXAMPLE = {"company": "Your Company", "address": "192.168.1.50", "timezone": "Europe/London",
           "data": "/mnt/tank/apps/docweb", "library": "/mnt/tank/TextLibrary", "shares": "/mnt/tank"}
MOUNT = '      - "/mnt/tank/Documents:/shares/Documents{}"\n'


def company(v):
    v = " ".join(v.split())
    if len(v) > 60 or re.search(r"[\x00-\x1f<>\[\]{}$`\\\"]", v):
        raise ValueError("up to 60 characters, without < > [ ] { } $ ` \\ or double quotes")
    return v


def address(v):
    ip = ipaddress.IPv4Address(v.strip())
    shared = ipaddress.ip_network("100.64.0.0/10")      # private networks such as Tailscale
    if ip.is_unspecified or ip.is_multicast or ip.is_reserved or not (ip.is_private or ip in shared):
        raise ValueError("use the address of this machine in your own network, for example 192.168.1.50, or 127.0.0.1 for this machine only")
    return str(ip)


def timezone(v):
    if not re.fullmatch(r"[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+)*", v.strip()):
        raise ValueError("for example Europe/London")
    return v.strip()


def folder(v):
    v = v.strip().rstrip("/")
    if not v.startswith("/") or ".." in v.split("/") or re.search(r"[\x00-\x1f:#$\"\\`]", v):
        raise ValueError("a full path on the NAS such as /mnt/tank/Documents, without : # $ \" ` or \\")
    return v


QUESTIONS = (
    ("company", company, "Company or office name, shown on the sign in page (empty for none)"),
    ("address", address, "IP address of the NAS in your network"),
    ("timezone", timezone, "Time zone, for example Europe/London"),
    ("shares", folder, "Folder that holds your shares on the NAS, for example /mnt/tank"),
    ("data", folder, "Folder for the settings and database of DocWeb"),
    ("library", folder, "Folder for the text copies (the Text Library)"),
)


def check_source(a, v):
    path = folder(v)
    if not path.startswith(a["shares"] + "/"):
        raise ValueError(f"must be inside {a['shares']}")
    for own in (a["data"], a["library"]):
        if own == path or own.startswith(path + "/") or path.startswith(own + "/"):
            raise ValueError("must be separate from the Text Library and from the folder of DocWeb")
    return path


def render(a):
    """(compose.yaml, ftc.yaml) with the answers in place of the example values."""
    marks = re.compile("|".join(re.escape(x) for x in sorted(EXAMPLE.values(), key=len, reverse=True)))
    answer = {example: a[key] for key, example in EXAMPLE.items()}

    def fill(text):      # one pass, longest example first, so an answer is never replaced again
        return marks.sub(lambda m: answer[m[0]], text)

    compose = (HERE / "compose.yaml").read_text("utf-8").replace("Made for your NAS by deploy/setup.py. The values below are examples.",
                                                                  "Made by deploy/setup.py.")
    if not a["company"]:
        compose = compose.replace(" for the documents of Your Company.", ".")
    before, rest = compose.split(MOUNT.format(""))
    between, after = rest.split(MOUNT.format(":ro"))
    mounts = [(p, "/shares" + p[len(a["shares"]):]) for p in a["folder"]]
    compose = (fill(before) + "".join(f'      - "{p}:{inside}"\n' for p, inside in mounts)
               + fill(between) + "".join(f'      - "{p}:{inside}:ro"\n' for p, inside in mounts) + fill(after))
    name = "company: " + json.dumps(a["company"], ensure_ascii=False)
    settings = "".join(name + line[len('company: "Your Company"'):] if line.startswith("company:") else fill(line)
                       for line in (HERE / "ftc.yaml").read_text("utf-8").splitlines(True))
    return compose, settings


def works(*cmd):
    try:
        return subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def missing():
    """What this machine lacks, as (what, what to do). Nothing is installed here: all programs that read documents are in the image."""
    out = []
    if platform.machine().lower() not in ("x86_64", "amd64"):
        out.append((f"an Intel or AMD processor (this is {platform.machine()})", "DocWeb was never tried on this kind of machine"))
    if not shutil.which("docker"):
        out.append(("Docker", "TrueNAS 24.10 or newer has it. Elsewhere install Docker Engine with the Compose plugin"))
    elif not works("docker", "info"):
        out.append(("a running Docker that you may use", "on TrueNAS open Apps and choose a pool first. Run this as root"))
    elif not shutil.which("midclt") and not works("docker", "compose", "version"):
        out.append(("the Compose plugin of Docker", "install docker-compose-plugin"))
    if not shutil.which("openssl"):
        out.append(("openssl", "it makes the certificate in step 3. Or bring your own certificate"))
    try:
        memory = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (ValueError, OSError, AttributeError):
        memory = None
    if memory and memory < 3.5e9:
        out.append((f"memory (there are {memory / 1e9:.1f} GB)", "DocWeb uses up to 3 GB while it reads scans"))
    return out


def check_machine(asked):
    if not asked and os.path.exists("/.dockerenv"):      # setup inside the image: the machine outside cannot be seen
        return True
    lacks = missing()
    for what, todo in lacks:
        print(f"MISSING  {what}: {todo}.")
    print("This machine does not have everything yet. See above." if lacks else "This machine has what DocWeb needs. The rest is inside the image.")
    return not lacks


def ask(text, check, given, default=""):
    """The checked answer. A value given as an option is never asked for, a wrong one stops the script."""
    while True:
        raw = given if given is not None else input(text + (f" [{default}]" if default else "") + ": ").strip() or default
        try:
            return check(raw)
        except ValueError as e:
            print(f"  {raw!r}: {e}")
            if given is not None:
                raise SystemExit(2)


def main():
    p = argparse.ArgumentParser(description="Write the settings of DocWeb for your NAS.")
    for key, _, text in QUESTIONS:
        p.add_argument("--" + key, help=text)
    p.add_argument("--folder", action="append", help="a folder with documents, repeat for more. DocWeb writes a text copy beside each document")
    p.add_argument("--check", action="store_true", help="only look whether this machine has what DocWeb needs")
    given = vars(p.parse_args())
    ready = check_machine(given["check"])
    if given["check"]:
        return 0 if ready else 1
    a = {}
    try:
        for key, check, text in QUESTIONS:
            default = {"data": "/apps/docweb", "library": "/TextLibrary"}.get(key)
            a[key] = ask(text, check, given[key], a["shares"] + default if default else "")
        a["folder"] = [ask("", lambda v: check_source(a, v), f) for f in given["folder"] or []]
        while not given["folder"]:
            more = ask("A folder with documents" + (", or Enter to finish" if a["folder"] else ""),
                       lambda v: check_source(a, v) if v or not a["folder"] else "", None)
            if not more:
                break
            a["folder"].append(more)
    except (EOFError, KeyboardInterrupt):
        print("\nStopped. Nothing was written.")
        return 2
    a["folder"] = list(dict.fromkeys(a["folder"]))
    target = Path(a["data"]) / "config"
    files = dict(zip(("compose.yaml", "ftc.yaml"), render(a)))
    for name in files:
        if (target / name).exists():
            print(f"{target / name} exists already. Nothing was written.")
            return 1
    target.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        with open(target / name, "x", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        print("Written:", target / name)
    print("Next: docs/INSTALL.md, step 3." if ready else "Before you go on with docs/INSTALL.md, step 3: add what is missing, then run setup.py --check.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
