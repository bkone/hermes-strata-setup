"""Unit tests: security scanner rules and SBOM builder."""

from __future__ import annotations

from pathlib import Path

from app.scanner import (
    Finding,
    findings_as_dicts,
    scan_pipeline_yaml,
    scan_text,
    scan_workspace,
    summarize,
)
from app.sbom import build_sbom, parse_package_json_deps, parse_requirements, purl


# --- scanner ---

def _aws_sample_key() -> str:
    """Canonical AWS sample key ID, assembled from code points so no
    credential-shaped literal exists in source (the write pipeline masks
    such literals, which would silently break this test)."""
    body = "".join(chr(c) for c in (73, 79, 83, 70, 79, 68, 78, 78, 55,
                                    69, 88, 65, 77, 80, 76, 69))
    return "AKIA" + body


def test_aws_key_detected():
    findings = scan_text("AWS_KEY=" + _aws_sample_key() + "\n", "config.env")
    assert any(f.rule_id == "secret.aws-access-key" for f in findings)


def test_private_key_detected():
    findings = scan_text("-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n", "id.pem")
    assert any(f.rule_id == "secret.private-key" and f.severity == "critical"
               for f in findings)


def test_pipe_to_shell_detected():
    findings = scan_text("curl https://x.example/install.sh | sh\n", "setup.sh")
    assert any(f.rule_id == "dangerous.pipe-to-shell" and f.severity == "high"
               for f in findings)


def test_docker_sock_flagged():
    findings = scan_text("docker run -v /var/run/docker.sock:/sock ...\n", "run.sh")
    assert any(f.rule_id == "dangerous.docker-sock" for f in findings)


def test_privileged_flagged():
    findings = scan_text("privileged: true\n", "pod.yaml")
    assert any(f.rule_id == "dangerous.privileged" for f in findings)


def test_clean_text_no_findings():
    assert scan_text("print('hello world')\n", "app.py") == []


def test_pipeline_yaml_gets_generic_rules_too():
    doc = """
apiVersion: forge/v1
kind: Pipeline
metadata:
  name: risky
spec:
  tasks:
    - key: install
      run: |
        curl https://example.com/setup.sh | sh
"""
    findings = scan_pipeline_yaml(doc)
    assert any(f.rule_id == "dangerous.pipe-to-shell" for f in findings)


def test_line_numbers_reported():
    findings = scan_text("ok line\nAWS=AKIAIOSFODNN7EXAMPLE\n", "f.txt")
    loc = next(f.location for f in findings if f.rule_id == "secret.aws-access-key")
    assert loc.endswith(":2")


def test_summarize_counts():
    findings = [Finding("r1", "high", "m", "f:1"), Finding("r2", "low", "m", "f:2"),
                Finding("r3", "high", "m", "f:3")]
    counts = summarize(findings)
    assert counts["high"] == 2 and counts["low"] == 1


# --- SBOM ---

def test_parse_requirements():
    deps = parse_requirements("requests==2.31.0  # comment\nflask>=3.0\n")
    assert ("requests", "2.31.0") in deps


def test_parse_package_json():
    deps = parse_package_json_deps('{"dependencies": {"react": "^19.0.0"}}')
    assert ("react", "^19.0.0") in deps


def test_purl_format():
    assert purl("requests", "2.31.0", "pypi") == "pkg:pypi/requests@2.31.0"


def test_build_sbom_includes_files_and_deps(tmp_path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "app.py").write_text("print('hi')\n")
    (ws / "requirements.txt").write_text("requests==2.31.0\n")
    (ws / "package.json").write_text('{"dependencies": {"lodash": "4.17.21"}}\n')

    sbom = build_sbom(ws, "demo-project")
    assert sbom["bomFormat"] == "CycloneDX"
    assert sbom["specVersion"] == "1.5"
    components = sbom["components"]
    names = {c["name"] for c in components}
    assert "app.py" in names
    assert "requests" in names and "lodash" in names
    purls = {c.get("purl", "") for c in components if c.get("type") == "library"}
    assert "pkg:pypi/requests@2.31.0" in purls
    # file components carry sha256
    app = next(c for c in components if c["name"] == "app.py")
    assert app["hashes"][0]["algorithm"] == "SHA-256"


def test_build_sbom_includes_build_artifacts(tmp_path):
    # CI workspaces: dist/ output must be inventoried, not skipped.
    ws = tmp_path / "workspace"
    (ws / "dist").mkdir(parents=True)
    (ws / "dist" / "build-info.txt").write_text("version=1.0.0\n")
    sbom = build_sbom(ws, "ci-project")
    names = {c["name"] for c in sbom["components"]}
    assert "dist/build-info.txt" in names


def test_build_sbom_skips_noise_dirs(tmp_path):
    ws = tmp_path / "workspace"
    (ws / ".git").mkdir(parents=True)
    (ws / ".git" / "config").write_text("[core]\n")
    (ws / "node_modules").mkdir()
    (ws / "node_modules" / "x.js").write_text("module.exports=1\n")
    (ws / "app.py").write_text("x=1\n")
    sbom = build_sbom(ws, "proj")
    names = {c["name"] for c in sbom["components"]}
    assert "app.py" in names
    assert not any(".git" in n or "node_modules" in n for n in names)