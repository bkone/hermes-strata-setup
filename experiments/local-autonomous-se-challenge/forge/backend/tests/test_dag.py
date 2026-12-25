"""Unit tests: DAG compilation, cycle detection, backoff math."""

from __future__ import annotations

import pytest

from app.pipelines import (
    PipelineError,
    build_graph,
    compute_backoff,
    parse_pipeline,
    validate_pipeline,
)

def _spec(tasks_yaml: str) -> str:
    return f"""
apiVersion: forge/v1
kind: Pipeline
metadata:
  name: t
spec:
  tasks:
{tasks_yaml}
"""


def test_graph_levels_and_order():
    spec = parse_pipeline(_spec("""
    - key: a
      run: echo a
    - key: b
      needs: [a]
      run: echo b
    - key: c
      needs: [a]
      run: echo c
    - key: d
      needs: [b, c]
      run: echo d
"""))
    graph = build_graph(spec)
    assert graph.levels == {"a": 0, "b": 1, "c": 1, "d": 2}
    assert graph.order.index("a") < graph.order.index("b")
    assert graph.order.index("b") < graph.order.index("d")
    assert graph.order.index("c") < graph.order.index("d")
    assert graph.dependents["a"] == ["b", "c"]


def test_parallel_root_tasks():
    spec = parse_pipeline(_spec("""
    - key: a
      run: echo a
    - key: b
      run: echo b
    - key: c
      run: echo c
"""))
    graph = build_graph(spec)
    assert graph.levels == {"a": 0, "b": 0, "c": 0}
    assert len(graph.order) == 3


def test_cycle_detected():
    spec = parse_pipeline(_spec("""
    - key: a
      needs: [c]
      run: echo a
    - key: b
      needs: [a]
      run: echo b
    - key: c
      needs: [b]
      run: echo c
"""))
    with pytest.raises(PipelineError) as exc_info:
        build_graph(spec)
    assert "cycle" in str(exc_info.value).lower()


def test_unknown_needs_rejected():
    spec = parse_pipeline(_spec("""
    - key: a
      needs: [ghost]
      run: echo a
"""))
    with pytest.raises(PipelineError):
        build_graph(spec)


def test_self_dependency_rejected():
    with pytest.raises(PipelineError):
        parse_pipeline(_spec("""
    - key: a
      needs: [a]
      run: echo a
"""))


def test_backoff_grows_and_caps():
    base = 2.0
    b1 = compute_backoff(base, 1)
    b3 = compute_backoff(base, 3)
    assert 1.6 <= b1 <= 2.4          # 2 * 2^0 ± 20%
    assert b3 > b1                    # exponential growth
    assert compute_backoff(base, 20) <= 30 * 1.2  # capped at 30 + jitter


def test_validate_pipeline_ok_and_bad():
    ok, errors = validate_pipeline(VALID := """
apiVersion: forge/v1
kind: Pipeline
metadata:
  name: ok
spec:
  tasks:
    - key: a
      run: echo a
""")
    assert ok and errors == []

    ok2, errors2 = validate_pipeline("not: a: mapping")
    assert not ok2 and errors2