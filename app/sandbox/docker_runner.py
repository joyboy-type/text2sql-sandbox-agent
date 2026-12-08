from __future__ import annotations

import asyncio
import json
import platform
import resource
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    import docker
except ImportError:  # pragma: no cover
    docker = None  # type: ignore[assignment]


@dataclass(frozen=True)
class SandboxResult:
    ok: bool
    execution_mode: str  # "docker_sdk" | "restricted_subprocess"
    elapsed_ms: float
    summary_stats: dict[str, Any]
    chart_type: str
    echarts_option: dict[str, Any]
    insights: list[str]
    error: str | None = None


@dataclass(frozen=True)
class RawSandboxExecResult:
    ok: bool
    execution_mode: str
    exit_code: int
    stdout: str
    stderr: str
    elapsed_ms: float
    timed_out: bool = False


class DockerPythonSandbox:
    """No-network, resource-capped Python sandbox backed by the official Docker Python SDK.

    Hardened Docker container parameters:
      network_mode="none"                     (zero outbound/inbound network access)
      read_only=True                          (immutable root filesystem)
      mem_limit="256m" / memswap_limit="256m" (strict RAM + zero swap escape)
      nano_cpus=500_000_000                   (0.5 vCPU ceiling)
      pids_limit=64                           (prevents fork bombs)
      security_opt=["no-new-privileges:true"]
      tmpfs={"/tmp": "rw,noexec,nosuid,size=32m"}

    When Docker daemon is unavailable on the host, falls back transparently to an
    isolated subprocess (`python -I`, stripped env, POSIX RLIMIT_CPU + timeout kill)
    and reports `execution_mode="restricted_subprocess"`.
    """

    def __init__(
        self,
        docker_image: str = "python:3.12-slim",
        timeout_s: float = 8.0,
        memory_limit: str = "256m",
        cpu_limit: float = 0.5,
        pids_limit: int = 64,
        prefer_docker: bool = True,
    ) -> None:
        self.docker_image = docker_image
        self.timeout_s = timeout_s
        self.memory_limit = memory_limit
        self.cpu_limit = cpu_limit
        self.pids_limit = pids_limit
        self.prefer_docker = prefer_docker
        self._worker_path = Path(__file__).resolve().parent / "analyzer_script.py"
        self._docker_client: Any = None
        self._docker_checked: bool = False
        self._linux_netns_ok: bool | None = None

    @staticmethod
    def _parse_memory_bytes(mem_str: str) -> int:
        s = mem_str.strip().lower()
        if s.endswith("g"):
            return int(float(s[:-1]) * 1024 * 1024 * 1024)
        if s.endswith("m"):
            return int(float(s[:-1]) * 1024 * 1024)
        if s.endswith("k"):
            return int(float(s[:-1]) * 1024)
        return int(s)

    def _linux_netns_available(self) -> bool:
        """Check whether unprivileged Linux `unshare --user --net` is supported."""
        if self._linux_netns_ok is not None:
            return self._linux_netns_ok
        if platform.system() != "Linux" or shutil.which("unshare") is None:
            self._linux_netns_ok = False
            return False
        try:
            probe = subprocess.run(
                ["unshare", "--user", "--net", "--map-root-user", "true"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2,
            )
            self._linux_netns_ok = probe.returncode == 0
        except Exception:
            self._linux_netns_ok = False
        return self._linux_netns_ok

    def build_docker_sdk_kwargs(self, script_dir: str, script_name: str) -> dict[str, Any]:
        """Return hardened Docker SDK `containers.run` configuration."""
        return {
            "image": self.docker_image,
            "command": ["python", "-I", f"/sandbox/{script_name}"],
            "network_mode": "none",
            "read_only": True,
            "mem_limit": self.memory_limit,
            "memswap_limit": self.memory_limit,
            "nano_cpus": int(self.cpu_limit * 1_000_000_000),
            "pids_limit": self.pids_limit,
            "security_opt": ["no-new-privileges:true"],
            "tmpfs": {"/tmp": "rw,noexec,nosuid,size=32m"},
            "volumes": {script_dir: {"bind": "/sandbox", "mode": "ro"}},
            "environment": {"PYTHONIOENCODING": "utf-8"},
            "detach": True,
            "stdin_open": False,
        }

    def build_docker_command(self) -> list[str]:
        """CLI equivalent of the Docker SDK flags (for auditability & docs)."""
        return [
            "docker",
            "run",
            "--rm",
            "-i",
            "--network",
            "none",
            "--read-only",
            "--memory",
            self.memory_limit,
            "--cpus",
            str(self.cpu_limit),
            "--pids-limit",
            str(self.pids_limit),
            "--security-opt",
            "no-new-privileges:true",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=32m",
            "-v",
            f"{self._worker_path}:/sandbox/analyzer_script.py:ro",
            self.docker_image,
            "python",
            "-I",
            "/sandbox/analyzer_script.py",
        ]

    def _get_docker_client(self) -> Any | None:
        if not self.prefer_docker or docker is None:
            return None
        if self._docker_checked:
            return self._docker_client
        self._docker_checked = True
        try:
            client = docker.from_env(timeout=2)
            client.ping()
            self._docker_client = client
        except Exception:
            self._docker_client = None
        return self._docker_client

    def _run_in_docker_sdk_sync(
        self, script_text: str, payload_json: str | None = None
    ) -> RawSandboxExecResult:
        client = self._get_docker_client()
        assert client is not None
        t0 = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="t2sql_sb_") as tmpdir:
            tmp = Path(tmpdir)
            (tmp / "worker.py").write_text(script_text, encoding="utf-8")
            if payload_json is not None:
                (tmp / "input.json").write_text(payload_json, encoding="utf-8")

            kwargs = self.build_docker_sdk_kwargs(str(tmp), "worker.py")
            if payload_json is not None:
                kwargs["command"] = [
                    "sh",
                    "-c",
                    "python -I /sandbox/worker.py < /sandbox/input.json",
                ]
            container = client.containers.run(**kwargs)
            try:
                wait_res = container.wait(timeout=self.timeout_s)
                exit_code = int(wait_res.get("StatusCode", 1))
                stdout = container.logs(stdout=True, stderr=False).decode(
                    "utf-8", errors="replace"
                )
                stderr = container.logs(stdout=False, stderr=True).decode(
                    "utf-8", errors="replace"
                )
                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                return RawSandboxExecResult(
                    ok=(exit_code == 0),
                    execution_mode="docker_sdk",
                    exit_code=exit_code,
                    stdout=stdout,
                    stderr=stderr,
                    elapsed_ms=elapsed_ms,
                    timed_out=False,
                )
            except Exception as exc:
                try:
                    container.kill()
                except Exception:
                    pass
                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                return RawSandboxExecResult(
                    ok=False,
                    execution_mode="docker_sdk",
                    exit_code=137,
                    stdout="",
                    stderr=f"Container killed/timed out: {exc}",
                    elapsed_ms=elapsed_ms,
                    timed_out=True,
                )
            finally:
                try:
                    container.remove(force=True)
                except Exception:
                    pass

    async def run_script(
        self, script_text: str, payload_json: str | None = None
    ) -> RawSandboxExecResult:
        """Execute a Python script inside:
        1) Docker SDK container (`docker_sdk`) if Docker daemon is reachable;
        2) Linux kernel user+network namespace (`linux_netns_sandbox`: `unshare --user --net` + `RLIMIT_AS/CPU`);
        3) Isolated subprocess (`restricted_subprocess`) on macOS without Docker.
        """
        if self._get_docker_client() is not None:
            return await asyncio.to_thread(
                self._run_in_docker_sdk_sync, script_text, payload_json
            )

        use_netns = self._linux_netns_available()
        mode = "linux_netns_sandbox" if use_netns else "restricted_subprocess"
        mem_bytes = self._parse_memory_bytes(self.memory_limit)

        t0 = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="t2sql_sb_") as tmpdir:
            worker = Path(tmpdir) / "worker.py"
            worker.write_text(script_text, encoding="utf-8")

            def _apply_posix_limits() -> None:
                cpu_cap = max(int(self.timeout_s), 2)
                resource.setrlimit(resource.RLIMIT_CPU, (cpu_cap, cpu_cap))
                if use_netns:
                    # Enforce hard virtual memory cap (OOMs memory bombs on Linux)
                    resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))

            cmd = (
                [
                    "unshare",
                    "--user",
                    "--net",
                    "--map-root-user",
                    sys.executable,
                    "-I",
                    str(worker),
                ]
                if use_netns
                else [sys.executable, "-I", str(worker)]
            )

            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env={"PATH": "/usr/bin:/bin", "PYTHONIOENCODING": "utf-8"},
                preexec_fn=_apply_posix_limits,
            )
            stdin_bytes = payload_json.encode("utf-8") if payload_json is not None else b""
            try:
                stdout_b, stderr_b = await asyncio.wait_for(
                    proc.communicate(input=stdin_bytes),
                    timeout=self.timeout_s,
                )
                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                rc = int(proc.returncode or 0)
                return RawSandboxExecResult(
                    ok=(rc == 0),
                    execution_mode=mode,
                    exit_code=rc,
                    stdout=stdout_b.decode("utf-8", errors="replace"),
                    stderr=stderr_b.decode("utf-8", errors="replace"),
                    elapsed_ms=elapsed_ms,
                    timed_out=(rc in (-9, -24, 137)),
                )
            except asyncio.TimeoutError:
                proc.kill()
                await proc.communicate()
                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                return RawSandboxExecResult(
                    ok=False,
                    execution_mode=mode,
                    exit_code=137,
                    stdout="",
                    stderr=f"Sandbox execution timed out after {self.timeout_s}s.",
                    elapsed_ms=elapsed_ms,
                    timed_out=True,
                )

    async def analyze_rows(
        self,
        question: str,
        columns: list[str],
        rows: list[dict[str, Any]],
    ) -> SandboxResult:
        payload_json = json.dumps(
            {"question": question, "columns": columns, "rows": rows},
            ensure_ascii=False,
            default=str,
        )
        script_text = self._worker_path.read_text(encoding="utf-8")
        raw = await self.run_script(script_text, payload_json=payload_json)
        if not raw.ok:
            return SandboxResult(
                ok=False,
                execution_mode=raw.execution_mode,
                elapsed_ms=raw.elapsed_ms,
                summary_stats={},
                chart_type="none",
                echarts_option={},
                insights=[],
                error=raw.stderr.strip() or f"Sandbox exited with code {raw.exit_code}",
            )

        data = json.loads(raw.stdout)
        return SandboxResult(
            ok=True,
            execution_mode=raw.execution_mode,
            elapsed_ms=raw.elapsed_ms,
            summary_stats=data.get("summary_stats", {}),
            chart_type=data.get("chart_type", "none"),
            echarts_option=data.get("echarts_option", {}),
            insights=data.get("insights", []),
        )
