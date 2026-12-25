"""Task runners: Docker-isolated containers (production) and a local sandbox
subprocess runner (dev/tests). Same interface; the executor doesn't care.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)


@dataclass
class TaskRequest:
    run_id: int
    task_key: str
    attempt: int
    image: str
    script: str
    env: dict[str, str]
    workspace: Path
    timeout_seconds: int
    network_isolation: bool = False
    cpu_limit: str = "2"
    memory_limit: str = "1g"


@dataclass
class TaskResult:
    exit_code: int
    duration_s: float
    error: str | None = None


EmitLine = "async callable(stream: str, text: str) -> None"


class BaseRunner(ABC):
    name: str = "base"

    @abstractmethod
    async def execute(
        self, req: TaskRequest, emit
    ) -> TaskResult: ...

    @abstractmethod
    async def kill(self, req: TaskRequest) -> None: ...


async def _pump(pipe, task_key: str, stream: str, emit, max_bytes: int) -> None:
    while True:
        line = await pipe.readline()
        if not line:
            break
        text = line.decode("utf-8", "replace").rstrip("\r\n")
        await emit(task_key, stream, text[:max_bytes])


class DockerRunner(BaseRunner):
    """One throwaway container per task attempt.

    Hardening: no privileged mode, all capabilities dropped, no new
    privileges, pids/CPU/memory caps, workspace is the only writable mount,
    optional network isolation. Env is passed via --env-file (never argv),
    and the file is removed after the run.
    """

    name = "docker"

    def __init__(self, settings, max_bytes: int = 16_384) -> None:
        self._settings = settings
        self._max_bytes = max_bytes

    def container_name(self, req: TaskRequest) -> str:
        return f"forge-task-{req.run_id}-{req.task_key}-{req.attempt}"

    def _host_path(self, container_path) -> str:
        """Map an in-container storage path to its host-visible equivalent.

        In Docker-out-of-Docker deployments the API's storage dir lives at a
        different absolute path inside the api container than on the host.
        The docker daemon resolves -v / --env-file paths on the HOST, so we
        translate using FORGE_HOST_STORAGE_DIR when configured. Without it,
        task file writes land in daemon-created host dirs invisible to the
        API (echo-only tasks still work).
        """
        s = self._settings
        prefix = str(s.storage_path)
        p = str(container_path)
        if s.host_storage_dir and p.startswith(prefix):
            rel = p[len(prefix):].lstrip("/\\")
            return str(Path(s.host_storage_dir) / rel) if rel else str(Path(s.host_storage_dir))
        return p

    async def execute(self, req: TaskRequest, emit) -> TaskResult:
        req.workspace.mkdir(parents=True, exist_ok=True)
        env_file = req.workspace / ".forge-env"
        env_file.write_text(
            "".join(f"{k}={v}\n" for k, v in req.env.items()), encoding="utf-8"
        )
        env_file.chmod(0o600)

        argv: list[str] = [
            "docker", "run", "--rm", "--name", self.container_name(req),
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
            "--pids-limit", "512", "--cpus", req.cpu_limit, "--memory", req.memory_limit,
            # -v sources are resolved by the DAEMON → host-side path.
            "-v", f"{self._host_path(req.workspace)}:/work", "-w", "/work",
            # --env-file is read CLIENT-SIDE by the docker CLI → the path as
            # seen by this process (inside the api container). The file's
            # contents travel to the daemon in the create request, not argv.
            "--env-file", str(env_file),
        ]
        if req.network_isolation:
            argv += ["--network", "none"]
        argv += [req.image, "sh", "-c", req.script]

        try:
            proc = await asyncio.create_subprocess_exec(
                *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
        except FileNotFoundError:
            return TaskResult(exit_code=127, duration_s=0.0, error="docker CLI not found")

        readers = asyncio.gather(
            _pump(proc.stdout, req.task_key, "stdout", emit, self._max_bytes),
            _pump(proc.stderr, req.task_key, "stderr", emit, self._max_bytes),
            return_exceptions=True,
        )
        try:
            rc = await asyncio.wait_for(proc.wait(), timeout=req.timeout_seconds)
        except asyncio.TimeoutError:
            await self.kill(req)
            await proc.wait()
            rc = -1
        pump_results = await readers
        for r in pump_results:
            if isinstance(r, BaseException):
                log.warning("log pump error for %s: %r", req.task_key, r)
        env_file.unlink(missing_ok=True)
        return TaskResult(
            exit_code=rc if rc >= 0 else 128 + abs(rc),
            duration_s=0.0,  # filled by caller using timing
            error=None if rc == 0 else f"container exited with {rc}",
        )

    async def kill(self, req: TaskRequest) -> None:
        name = self.container_name(req)
        try:
            proc = await asyncio.create_subprocess_exec(
                "docker", "stop", "-t", "5", name,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.wait(), timeout=10)
        except (asyncio.TimeoutError, FileNotFoundError):
            pass


class LocalSandboxRunner(BaseRunner):
    """Subprocess with a stripped environment. NOT a security boundary —
    development and tests only (FORGE_RUNNER=local)."""

    name = "local-sandbox"

    def __init__(self, settings, max_bytes: int = 16_384) -> None:
        self._max_bytes = max_bytes
        self._procs: dict[tuple[int, str, int], asyncio.subprocess.Process] = {}

    def _key(self, req: TaskRequest) -> tuple[int, str, int]:
        return (req.run_id, req.task_key, req.attempt)

    async def execute(self, req: TaskRequest, emit) -> TaskResult:
        req.workspace.mkdir(parents=True, exist_ok=True)
        base_env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(req.workspace),
            "FORGE_RUN_ID": str(req.run_id),
            "FORGE_TASK_KEY": req.task_key,
            "FORGE_ATTEMPT": str(req.attempt),
        }
        base_env.update(req.env)
        proc = await asyncio.create_subprocess_exec(
            "/bin/sh", "-c", req.script,
            cwd=str(req.workspace), env=base_env,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        self._procs[self._key(req)] = proc
        try:
            readers = asyncio.gather(
                _pump(proc.stdout, req.task_key, "stdout", emit, self._max_bytes),
                _pump(proc.stderr, req.task_key, "stderr", emit, self._max_bytes),
                return_exceptions=True,
            )
            try:
                rc = await asyncio.wait_for(proc.wait(), timeout=req.timeout_seconds)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                rc = -1
            pump_results = await readers
            for r in pump_results:
                if isinstance(r, BaseException):
                    log.warning("log pump error for %s: %r", req.task_key, r)
        finally:
            self._procs.pop(self._key(req), None)
        return TaskResult(
            exit_code=rc if rc >= 0 else 128 + abs(rc),
            duration_s=0.0,
            error=None if rc == 0 else f"process exited with {rc}",
        )

    async def kill(self, req: TaskRequest) -> None:
        proc = self._procs.get(self._key(req))
        if proc is not None and proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=2)
            except asyncio.TimeoutError:
                proc.kill()


def make_runner(settings) -> BaseRunner:
    if settings.runner_mode == "docker":
        if shutil.which("docker") is None:
            log.warning(
                "FORGE_RUNNER=docker but no docker CLI on PATH; "
                "falling back to local sandbox (dev only)"
            )
            return LocalSandboxRunner(settings)
        if settings.host_storage_dir is None:
            log.warning(
                "FORGE_HOST_STORAGE_DIR is not set: task file writes will land "
                "in daemon-created host paths invisible to the API. Set it to "
                "the host-side path of FORGE_STORAGE_DIR for artifact capture."
            )
        return DockerRunner(settings)
    return LocalSandboxRunner(settings)