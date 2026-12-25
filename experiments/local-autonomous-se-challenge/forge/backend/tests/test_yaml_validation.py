"""Unit tests: YAML parsing and validation rules."""

from __future__ import annotations

import pytest

from app.pipelines import PipelineError, parse_pipeline

BASE = """
apiVersion: forge/v1
kind: Pipeline
metadata:
  name: p
spec:
  tasks:
    - key: a
      run: echo a
"""


def test_valid_parses():
    spec = parse_pipeline(BASE)
    assert spec.name == "p"
    assert len(spec.tasks) == 1
    assert spec.tasks[0].key == "a"


def test_wrong_api_version():
    with pytest.raises(PipelineError) as e:
        parse_pipeline(BASE.replace("forge/v1", "v2"))
    assert any("apiVersion" in err for err in e.value.errors)


def test_wrong_kind():
    with pytest.raises(PipelineError):
        parse_pipeline(BASE.replace("kind: Pipeline", "kind: Deployment"))


def test_duplicate_task_keys():
    doc = BASE + """    - key: a
      run: echo again
"""
    with pytest.raises(PipelineError) as e:
        parse_pipeline(doc)
    assert any("duplicate" in err for err in e.value.errors)


def test_invalid_key_pattern():
    doc = BASE.replace("key: a", "key: Bad_Key!")
    with pytest.raises(PipelineError):
        parse_pipeline(doc)


def test_empty_script_rejected():
    doc = BASE.replace("run: echo a", "run: '   '")
    with pytest.raises(PipelineError):
        parse_pipeline(doc)


def test_bad_secret_name():
    doc = BASE + """  secrets: [lower_case]
"""
    doc = doc.replace("spec:\n  tasks:", "spec:\n  secrets: [bad-name]\n  tasks:")
    with pytest.raises(PipelineError):
        parse_pipeline(doc)


def test_concurrency_bounds():
    doc = BASE.replace("spec:\n  tasks:", "spec:\n  concurrency: 999\n  tasks:")
    with pytest.raises(PipelineError):
        parse_pipeline(doc)


def test_yaml_injection_tag_rejected():
    doc = """
apiVersion: forge/v1
kind: Pipeline
metadata: !!python/object/apply:os.system ['echo pwned']
  name: p
spec:
  tasks:
    - key: a
      run: echo a
"""
    with pytest.raises(Exception):
        parse_pipeline(doc)


def test_oversized_yaml_rejected():
    huge = BASE + ("# " + "x" * 300_000 + "\n")
    with pytest.raises(PipelineError) as e:
        parse_pipeline(huge)
    assert any("exceeds" in err for err in e.value.errors)