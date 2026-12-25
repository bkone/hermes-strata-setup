"""CycloneDX 1.5 SBOM generation from a project workspace.

Components: every workspace file (path, sha256, size) plus libraries parsed
from requirements.txt / package.json with PURLs. Deterministic and offline.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

# Note: build output (dist/, build/) is intentionally INCLUDED — in a CI
# workspace the artifacts are part of what the SBOM must inventory.
SKIP_DIRS = {".git", "node_modules", ".venv", "__pycache__", ".forge", "data"}
MAX_FILES = 5000
MAX_FILE_BYTES = 10 * 1024 * 1024
REQ_LINE = re.compile(r"^\s*([A-Za-z0-9._-]+)\s*==\s*([A-Za-z0-9._+-]+)")
PKG_DEP = re.compile(r'"([A-Za-z0-9@/._-]+)"\s*:\s*"([0-9^~><=.*][^"]*)"')


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def parse_requirements(text: str) -> list[tuple[str, str]]:
    out = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        m = REQ_LINE.match(line)
        if m:
            out.append((m.group(1), m.group(2)))
    return out


def parse_package_json_deps(text: str) -> list[tuple[str, str]]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    deps: list[tuple[str, str]] = []
    for section in ("dependencies", "devDependencies"):
        for name, ver in (data.get(section) or {}).items():
            deps.append((name, str(ver)))
    return deps


def purl(name: str, version: str, ptype: str) -> str:
    return f"pkg:{ptype}/{name}@{version}"


def build_sbom(workspace: Path, project_name: str) -> dict:
    """Returns a CycloneDX 1.5 JSON-serializable dict."""
    components: list[dict] = []
    libs: dict[tuple[str, str], dict] = {}

    files_seen = 0
    for path in sorted(workspace.rglob("*")):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.relative_to(workspace).parts):
            continue
        files_seen += 1
        if files_seen > MAX_FILES:
            break
        size = path.stat().st_size
        entry: dict = {
            "type": "file",
            "name": str(path.relative_to(workspace)),
        }
        if size <= MAX_FILE_BYTES:
            entry["hashes"] = [{"algorithm": "SHA-256", "content": _sha256_file(path)}]
        entry["properties"] = [{"name": "forge:bytes", "value": str(size)}]
        components.append(entry)

        rel = str(path.relative_to(workspace))
        if path.name == "requirements.txt":
            for name, ver in parse_requirements(path.read_text("utf-8", "replace")):
                key = ("pypi", name.lower(), ver)
                libs.setdefault(key, {
                    "type": "library",
                    "name": name,
                    "version": ver,
                    "purl": purl(name, ver, "pypi"),
                    "properties": [{"name": "forge:source", "value": rel}],
                })
        elif path.name == "package.json":
            for name, ver in parse_package_json_deps(path.read_text("utf-8", "replace")):
                key = ("npm", name, ver)
                libs.setdefault(key, {
                    "type": "library",
                    "name": name,
                    "version": ver,
                    "purl": purl(name, ver, "npm"),
                    "properties": [{"name": "forge:source", "value": rel}],
                })

    components.extend(libs.values())
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "tools": [{"vendor": "forge", "name": "forge-sbom", "version": "1.0.0"}],
            "componentRoot": f"project:{project_name}",
            "fileCount": files_seen,
        },
        "components": components,
    }