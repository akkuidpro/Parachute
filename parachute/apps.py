"""Names of the apps on this PC, from the Start menu. Read locally; only the names
(never paths) are ever given to the model, and only while a task runs."""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
from pathlib import Path

log = logging.getLogger("parachute.apps")

SKIP = re.compile(
    r"\b(uninstall|deinstall|readme|read me|help|documentation|release notes|license|website|"
    r"manual|changelog|support|feedback hub|what's new)\b",
    re.I,
)
MAX_PROMPT_CHARS = 4000


def _clean(names) -> list[str]:
    seen, out = set(), []
    for n in names:
        n = re.sub(r"\s+", " ", str(n)).strip()
        if not n or len(n) > 60 or SKIP.search(n):
            continue
        key = n.lower()
        if key not in seen:
            seen.add(key)
            out.append(n)
    return sorted(out, key=str.lower)


def _start_apps() -> list[str]:
    """Windows' own list of Start menu apps (desktop and Store apps)."""
    cmd = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
           "Get-StartApps | ForEach-Object { $_.Name }")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    out = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", cmd],
        capture_output=True, timeout=20, creationflags=flags,
    )
    return out.stdout.decode("utf-8", "replace").splitlines()


def _start_menu_shortcuts() -> list[str]:
    roots = [Path(os.environ.get("ProgramData", r"C:\ProgramData")),
             Path(os.environ.get("APPDATA", ""))]
    names = []
    for root in roots:
        folder = root / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        if folder.is_dir():
            names += [p.stem for p in folder.rglob("*") if p.suffix.lower() in {".lnk", ".url"}]
    return names


def installed_apps() -> list[str]:
    if sys.platform != "win32":
        return []
    names: list[str] = []
    try:
        names += _start_apps()
    except Exception as e:
        log.info("Get-StartApps failed (%s); using Start menu shortcuts only", e)
    names += _start_menu_shortcuts()
    apps = _clean(names)
    log.info("Found %d apps in the Start menu", len(apps))
    return apps


def prompt_list(apps: list[str]) -> str:
    text = ", ".join(apps)
    if len(text) > MAX_PROMPT_CHARS:
        text = text[:MAX_PROMPT_CHARS].rsplit(", ", 1)[0] + ", ..."
    return text
