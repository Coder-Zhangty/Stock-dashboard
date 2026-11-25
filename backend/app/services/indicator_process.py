"""Bounded worker process and its trusted entry point, shared on Windows and Linux."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys

from app.services.indicator_sandbox import SandboxError, evaluate

WORKER = Path(__file__).with_name("indicator_worker.py")
SLOTS = asyncio.Semaphore(4)


class SandboxTimeout(RuntimeError):
    pass


async def run_indicator(code: str, rows: dict, params: dict, outputs: dict, sessions: list[int] | None,
                        timeout: float = 2.0) -> dict:
    request = json.dumps({"code": code, "rows": rows, "params": params, "outputs": outputs, "sessions": sessions},
                         allow_nan=False).encode()
    if len(request) > 180_000:
        raise SandboxError("Indicator input exceeds the worker limit")
    env = {key: value for key, value in os.environ.items()
           if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LANG", "LC_ALL"}}
    env.update({"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"})
    try:
        await asyncio.wait_for(SLOTS.acquire(), timeout=3)
    except TimeoutError as exc:
        raise SandboxTimeout("Indicator workers are busy; retry shortly") from exc
    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-I", str(WORKER), cwd=str(WORKER.parent), env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            stdout, _ = await asyncio.wait_for(process.communicate(request), timeout=timeout)
        except (TimeoutError, asyncio.CancelledError) as exc:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            await process.communicate()
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise SandboxTimeout("Indicator execution timed out") from exc
        if process.returncode != 0 or not stdout or len(stdout) > 280_000:
            raise SandboxError("Indicator worker returned no valid result")
        response = json.loads(stdout)
        if "error" in response:
            raise SandboxError(response["error"])
        return response["data"]
    finally:
        SLOTS.release()


def worker_main():
    try:
        request = json.loads(sys.stdin.buffer.read(180_001))
        response = {"data": evaluate(**request)}
    except (SandboxError, ValueError, TypeError, OverflowError) as exc:
        response = {"error": str(exc)[:300]}
    sys.stdout.write(json.dumps(response, ensure_ascii=True, allow_nan=False))
