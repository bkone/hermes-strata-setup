"""Deterministic built-in security scanner + optional external engine merge.

No external services are required. When trivy/syft are present on the host
they are invoked and their findings merged; absence is reported honestly.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
from dataclasses import dataclass, asdict
from pathlib import Path

MAX_SCAN_FILES = 200
MAX_FILE_BYTES = 1_000_000
TEXT_EXT = {".py", ".js", ".ts", ".jsx", ".tsx", ".sh", ".yml", ".yaml", ".txt",
            ".md", ".json", ".toml", ".cfg", ".ini", ".env", ".dockerfile", ".tf"}

# (rule_id, regex, severity, message)
TEXT_RULES: list[tuple[str, str, str, str]] = [
    ("secret.aws-access-key", r"\bAKIA[0-9A-Z]{16}\b", "high",
     "AWS access key ID pattern detected"),
    ("secret.private-key", r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----",
     "critical", "Private key material detected"),
    ("secret.generic-assignment",
     r"(?i)\b(?:password|passwd|secret|api[_-]?key|apikey|access[_-]?token|auth[_-]?token)"
     r"\s*[:=]\s*['\"][A-Za-z0-9_\-./+=]{16,}['\"]",
     "medium", "Possible hardcoded credential in assignment"),
    ("secret.high-entropy-token",
     r"(?i)\b(?:token|secret|key|password)\b\s*[:=]\s*['\"]?[A-Za-z0-9+/=_\-]{40,}['\"]?",
     "medium", "High-entropy token-like string assigned to a secret-named field"),
    ("dangerous.pipe-to-shell", r"\b(?:curl|wget)\b[^|\n]*\|\s*(?:sh|bash|zsh|python\d?)\b",
     "high", "Piping remote content directly into a shell"),
    ("dangerous.docker-sock", r"/var/run/docker\.sock", "critical",
     "Docker socket mount/reference — container escape risk"),
    ("dangerous.privileged", r"(?i)\bprivileged\s*:\s*true\b|--privileged\b|--cap-add\b",
     "high", "Privileged container configuration"),
    ("dangerous.host-namespace", r"(?i)host(?:PID|IPC|Network)\s*:\s*true|--net=host|--pid=host|--ipc=host",
     "high", "Host namespace sharing in container config"),
    ("weak.crypto-hash", r"\bmd5\(|\bsha1\(", "low",
     "Weak hash function usage (md5/sha1)"),
]

PIPELINE_RULES: list[tuple[str, str, str, str]] = [
    ("pipeline.unsafe-yaml-tag", r"!{1,2}(?!<)[A-Za-z/]", "medium",
     "Non-safe YAML tag present (parser uses safe_load; reject such docs)"),
    ("pipeline.secret-in-env",
     r"(?i)\b(?:password|secret|api[_-]?key|token)\s*:\s*['\"]?[A-Za-z0-9_\-./+=]{16,}['\"]?",
     "medium", "Literal credential in pipeline env block — use the vault"),
]


@dataclass
class Finding:
    rule_id: str
    severity: str  # info | low | medium | high | critical
    message: str
    location: str


def scan_text(text: str, location: str, rules=None) -> list[Finding]:
    rules = rules or TEXT_RULES
    out: list[Finding] = []
    for rule_id, pattern, severity, message in rules:
        for m in re.finditer(pattern, text):
            line_no = text.count("\n", 0, m.start()) + 1
            out.append(Finding(rule_id, severity, message, f"{location}:{line_no}"))
            if len(out) >= 50:  # bound per file
                break
    return out


def scan_workspace(workspace: Path) -> list[Finding]:
    findings: list[Finding] = []
    seen = 0
    for path in sorted(workspace.rglob("*")):
        if not path.is_file() or seen >= MAX_SCAN_FILES:
            continue
        rel = path.relative_to(workspace)
        if any(part in {".git", "node_modules", ".venv"} for part in rel.parts):
            continue
        if path.suffix.lower() not in TEXT_EXT and path.name not in (
            "Dockerfile", "Makefile", ".env"
        ):
            continue
        if path.stat().st_size > MAX_FILE_BYTES:
            continue
        seen += 1
        try:
            text = path.read_text("utf-8", "replace")
        except OSError:
            continue
        findings.extend(scan_text(text, str(rel)))
    return findings


def scan_pipeline_yaml(yaml_text: str) -> list[Finding]:
    """Pipeline docs get both the pipeline-specific rules and the generic
    text rules (scripts embedded in YAML can carry dangerous patterns)."""
    findings = scan_text(yaml_text, "pipeline.yaml", PIPELINE_RULES)
    findings.extend(scan_text(yaml_text, "pipeline.yaml", TEXT_RULES))
    return findings


def summarize(findings: list[Finding]) -> dict[str, int]:
    counts = {"info": 0, "low": 0, "medium": 0, "high": 0, "critical": 0}
    for f in findings:
        counts[f.severity] = counts.get(f.severity, 0) + 1
    return counts


async def external_engines(workspace: Path) -> list[dict]:
    """Run trivy/syft when installed; merge minimal results. Honest about absence."""
    notes: list[dict] = []
    trivy = shutil.which("trivy")
    if trivy:
        proc = await asyncio.create_subprocess_exec(
            trivy, "fs", "--scanners", "vuln,secret", "--format", "json",
            "--quiet", str(workspace),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=120)
            data = json.loads(stdout or b"{}")
            results = data.get("Results") or []
            notes.append({
                "engine": "trivy",
                "findings": sum(len(r.get("Misconfigurations", []) or []) +
                                len(r.get("Vulnerabilities", []) or []) +
                                len(r.get("Secrets", []) or []) for r in results),
                "status": "ran",
            })
        except (asyncio.TimeoutError, json.JSONDecodeError):
            notes.append({"engine": "trivy", "status": "failed"})
    else:
        notes.append({"engine": "trivy", "status": "not-installed"})

    syft = shutil.which("syft")
    if syft:
        proc = await asyncio.create_subprocess_exec(
            syft, "dir", str(workspace), "--format", "cyclonedx", "--quiet",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=120)
            notes.append({"engine": "syft", "status": "ran",
                          "bytes": len(stdout or b"")})
        except asyncio.TimeoutError:
            notes.append({"engine": "syft", "status": "failed"})
    else:
        notes.append({"engine": "syft", "status": "not-installed"})
    return notes


def findings_as_dicts(findings: list[Finding]) -> list[dict]:
    return [asdict(f) for f in findings]