"""Pipeline YAML parsing, validation, and DAG compilation.

Only yaml.safe_load is used — no arbitrary object construction from YAML.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import yaml
from pydantic import BaseModel, Field, ConfigDict

API_VERSION = "forge/v1"
KIND = "Pipeline"
MAX_YAML_BYTES = 256 * 1024
MAX_SCRIPT_BYTES = 64 * 1024
KEY_RE = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
SECRET_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,62}$")


class PipelineError(Exception):
    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("; ".join(errors))


class RetryPolicy(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    max_attempts: int = Field(1, validation_alias="maxAttempts")
    backoff_seconds: float = Field(2.0, validation_alias="backoffSeconds")


class TaskSpec(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    key: str
    needs: list[str] = Field(default_factory=list)
    image: str | None = None
    timeout_seconds: int | None = Field(None, validation_alias="timeoutSeconds")
    retry: RetryPolicy | None = None
    run: str
    network_isolation: bool = Field(False, validation_alias="networkIsolation")


class PipelineSpec(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    name: str
    image: str
    concurrency: int = 4
    timeout_seconds: int | None = Field(None, validation_alias="timeoutSeconds")
    retry: RetryPolicy | None = None
    env: dict[str, str] = Field(default_factory=dict)
    secrets: list[str] = Field(default_factory=list)
    network_isolation: bool = Field(False, validation_alias="networkIsolation")
    tasks: list[TaskSpec] = Field(default_factory=list)


def parse_pipeline(text: str) -> PipelineSpec:
    """Parse + validate a pipeline YAML document. Raises PipelineError."""
    if len(text.encode("utf-8")) > MAX_YAML_BYTES:
        raise PipelineError([f"pipeline YAML exceeds {MAX_YAML_BYTES} bytes"])
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise PipelineError([f"invalid YAML: {exc}"]) from exc
    if not isinstance(doc, dict):
        raise PipelineError(["document must be a mapping"])

    errors: list[str] = []
    if doc.get("apiVersion") != API_VERSION:
        errors.append(f"apiVersion must be {API_VERSION!r}")
    if doc.get("kind") != KIND:
        errors.append(f"kind must be {KIND!r}")
    metadata = doc.get("metadata") or {}
    name = metadata.get("name", "")
    if not isinstance(name, str) or not name or len(name) > 64:
        errors.append("metadata.name must be a non-empty string (<=64 chars)")
    spec_raw = doc.get("spec") or {}
    if not isinstance(spec_raw, dict):
        errors.append("spec must be a mapping")
        raise PipelineError(errors)

    # --- spec-level checks ---
    tasks_raw = spec_raw.get("tasks")
    if not isinstance(tasks_raw, list) or not tasks_raw:
        errors.append("spec.tasks must be a non-empty list")
    concurrency = spec_raw.get("concurrency", 4)
    if not isinstance(concurrency, int) or not (1 <= concurrency <= 64):
        errors.append("spec.concurrency must be an integer in [1, 64]")
    timeout = spec_raw.get("timeoutSeconds")
    if timeout is not None and (not isinstance(timeout, int) or timeout <= 0):
        errors.append("spec.timeoutSeconds must be a positive integer")

    seen_keys: set[str] = set()
    task_specs: list[TaskSpec] = []
    for i, t in enumerate(tasks_raw if isinstance(tasks_raw, list) else []):
        if not isinstance(t, dict):
            errors.append(f"tasks[{i}] must be a mapping")
            continue
        key = t.get("key", "")
        if not isinstance(key, str) or not KEY_RE.match(key):
            errors.append(f"tasks[{i}].key {key!r} invalid (need ^[a-z][a-z0-9-]{{0,30}}$)")
            continue
        if key in seen_keys:
            errors.append(f"duplicate task key {key!r}")
            continue
        seen_keys.add(key)
        script = t.get("run", "")
        if not isinstance(script, str) or not script.strip():
            errors.append(f"task {key!r}: 'run' must be a non-empty script")
            continue
        if len(script.encode("utf-8")) > MAX_SCRIPT_BYTES:
            errors.append(f"task {key!r}: script exceeds {MAX_SCRIPT_BYTES} bytes")
            continue
        needs = t.get("needs", [])
        if not isinstance(needs, list) or any(not isinstance(n, str) for n in needs):
            errors.append(f"task {key!r}: 'needs' must be a list of strings")
            continue
        for n in needs:
            if n == key:
                errors.append(f"task {key!r} cannot depend on itself")
        try:
            task_specs.append(TaskSpec.model_validate(t))
        except Exception as exc:
            errors.append(f"task {key!r}: {exc}")

    secrets = spec_raw.get("secrets", [])
    if not isinstance(secrets, list):
        errors.append("spec.secrets must be a list")
        secrets = []
    for s in secrets:
        if not isinstance(s, str) or not SECRET_NAME_RE.match(s):
            errors.append(f"spec.secrets entry {s!r} invalid (need ^[A-Z][A-Z0-9_]{{0,62}}$)")

    env = spec_raw.get("env", {})
    if not isinstance(env, dict) or any(not isinstance(v, str) for v in env.values()):
        errors.append("spec.env must be a mapping with string values")
        env = {}

    if errors:
        raise PipelineError(errors)

    try:
        retry_raw = spec_raw.get("retry")
        retry = RetryPolicy.model_validate(retry_raw) if retry_raw else None
        if retry and retry.max_attempts < 1:
            errors.append("retry.maxAttempts must be >= 1")
    except Exception as exc:
        errors.append(f"spec.retry: {exc}")
    if errors:
        raise PipelineError(errors)

    return PipelineSpec(
        name=name,
        image=spec_raw.get("image", "python:3.12-slim"),
        concurrency=concurrency if isinstance(concurrency, int) else 4,
        timeout_seconds=timeout,
        retry=retry,
        env=env,
        secrets=[s for s in secrets if isinstance(s, str)],
        network_isolation=bool(spec_raw.get("networkIsolation", False)),
        tasks=task_specs,
    )


@dataclass
class DagGraph:
    spec: PipelineSpec
    tasks: dict[str, TaskSpec] = field(default_factory=dict)
    edges: dict[str, list[str]] = field(default_factory=dict)   # key -> needs
    dependents: dict[str, list[str]] = field(default_factory=dict)  # key -> dependents
    levels: dict[str, int] = field(default_factory=dict)
    order: list[str] = field(default_factory=list)  # topological order


def build_graph(spec: PipelineSpec) -> DagGraph:
    """Compile a validated spec into a DAG. Raises PipelineError on bad edges/cycles."""
    keys = [t.key for t in spec.tasks]
    if len(keys) != len(set(keys)):
        raise PipelineError([f"duplicate task key in {keys}"])
    graph = DagGraph(spec=spec, tasks={t.key: t for t in spec.tasks})
    graph.edges = {t.key: list(t.needs) for t in spec.tasks}
    graph.dependents = {k: [] for k in keys}
    for k, needs in graph.edges.items():
        for n in needs:
            if n not in graph.tasks:
                raise PipelineError([f"task {k!r} needs unknown task {n!r}"])
            graph.dependents[n].append(k)

    # cycle detection (iterative DFS, 0=white 1=gray 2=black)
    color: dict[str, int] = {k: 0 for k in keys}
    for start in keys:
        if color[start] != 0:
            continue
        stack: list[tuple[str, iter[str]]] = [(start, iter(graph.edges[start]))]
        color[start] = 1
        path: list[str] = [start]
        try:
            while stack:
                node, children = stack[-1]
                advanced = False
                for child in children:
                    if color[child] == 1:
                        cycle = path[path.index(child):] + [child]
                        raise PipelineError([f"dependency cycle: {' -> '.join(cycle)}"])
                    if color[child] == 0:
                        color[child] = 1
                        path.append(child)
                        stack.append((child, iter(graph.edges[child])))
                        advanced = True
                        break
                if not advanced:
                    color[node] = 2
                    path.pop()
                    stack.pop()
        except PipelineError:
            raise

    # longest-path levels + topological order (Kahn)
    indeg: dict[str, int] = {k: len(graph.edges[k]) for k in keys}
    graph.levels = {k: 0 for k in keys}
    order: list[str] = []
    ready = [k for k in keys if indeg[k] == 0]
    while ready:
        k = ready.pop(0)
        order.append(k)
        for d in graph.dependents[k]:
            graph.levels[d] = max(graph.levels[d], graph.levels[k] + 1)
            indeg[d] -= 1
            if indeg[d] == 0:
                ready.append(d)
    if len(order) != len(keys):  # safety net; cycle detection above should catch this
        raise PipelineError(["graph is not a DAG (cycle detected)"])
    graph.order = order
    return graph


def validate_pipeline(text: str) -> tuple[bool, list[str]]:
    """API-friendly validation: returns (ok, errors)."""
    try:
        spec = parse_pipeline(text)
        build_graph(spec)
        return True, []
    except PipelineError as exc:
        return False, exc.errors


def compute_backoff(base_seconds: float, attempt: int, cap: float = 30.0) -> float:
    """Exponential backoff with ±20% jitter. Pure — unit-testable.

    Jitter uses the `secrets` CSPRNG (not `random`) so the module carries
    no weak-RNG findings; jitter only needs dispersion, not secrecy.
    """
    import secrets as _secrets

    raw = min(base_seconds * (2 ** (attempt - 1)), cap)
    # 0.80 .. 1.20 in 1% steps
    factor = 0.8 + _secrets.randbelow(41) / 100.0
    return raw * factor