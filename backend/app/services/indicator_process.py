"""Bounded worker process and its trusted entry point, shared on Windows and Linux."""
from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
import sys
from weakref import WeakValueDictionary

from app.services.indicator_sandbox import SandboxError, evaluate

WORKER = Path(__file__).with_name("indicator_worker.py")
INPUT_LIMIT = 180_000
OUTPUT_LIMIT = 280_000


@dataclass
class Worker:
    process: asyncio.subprocess.Process
    jobs: int = 0


class WorkerPool:
    def __init__(self):
        self.slots = asyncio.Semaphore(4)
        self.idle: list[Worker] = []
        self.closing = False

    async def close(self):
        self.closing = True
        await asyncio.gather(*(stop(worker.process) for worker in self.idle))
        self.idle.clear()


POOLS: dict[asyncio.AbstractEventLoop, WorkerPool] = {}
FALLBACK_SLOTS: WeakValueDictionary = WeakValueDictionary()


@asynccontextmanager
async def indicator_workers():
    loop = asyncio.get_running_loop()
    pool = WorkerPool()
    POOLS[loop] = pool
    try:
        yield
    finally:
        POOLS.pop(loop, None)
        await pool.close()


class SandboxTimeout(RuntimeError):
    pass


async def stop(process: asyncio.subprocess.Process):
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
    await process.communicate()


async def exchange(process: asyncio.subprocess.Process, request: bytes):
    process.stdin.write(request + b"\n")
    await process.stdin.drain()
    return await process.stdout.readline()


async def run_indicator(code: str, rows: dict, params: dict, outputs: dict, sessions: list[int] | None,
                         timeout: float = 1.5) -> dict:
    request = json.dumps({"code": code, "rows": rows, "params": params, "outputs": outputs, "sessions": sessions},
                         allow_nan=False).encode()
    if len(request) > INPUT_LIMIT:
        raise SandboxError("Indicator input exceeds the worker limit")
    loop = asyncio.get_running_loop()
    pool = POOLS.get(loop)
    slots = pool.slots if pool else FALLBACK_SLOTS.setdefault(loop, asyncio.Semaphore(4))
    try:
        await asyncio.wait_for(slots.acquire(), timeout=3)
    except TimeoutError as exc:
        raise SandboxTimeout("Indicator workers are busy; retry shortly") from exc
    worker = None
    healthy = False
    try:
        while pool and pool.idle:
            candidate = pool.idle.pop()
            if candidate.process.returncode is None:
                worker = candidate
                break
        if worker is None:
            env = {key: value for key, value in os.environ.items()
                   if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LANG", "LC_ALL"}}
            env.update({"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"})
            worker = Worker(await asyncio.create_subprocess_exec(
                sys.executable, "-I", str(WORKER), cwd=str(WORKER.parent), env=env, limit=OUTPUT_LIMIT + 2,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            ))
            try:
                ready = await asyncio.wait_for(worker.process.stdout.readline(), timeout=10)
            except TimeoutError as exc:
                raise SandboxTimeout("Indicator worker initialization timed out") from exc
            if ready != b'{"ready":true}\n' and ready != b'{"ready":true}\r\n':
                raise SandboxError("Indicator worker initialization failed")
        try:
            stdout = await asyncio.wait_for(exchange(worker.process, request), timeout=timeout)
        except TimeoutError as exc:
            raise SandboxTimeout("Indicator execution timed out") from exc
        except (BrokenPipeError, ConnectionResetError, ValueError) as exc:
            raise SandboxError("Indicator worker returned no valid result") from exc
        if not stdout or len(stdout) > OUTPUT_LIMIT or not stdout.endswith(b"\n"):
            raise SandboxError("Indicator worker returned no valid result")
        try:
            response = json.loads(stdout)
        except ValueError as exc:
            raise SandboxError("Indicator worker returned no valid result") from exc
        healthy = isinstance(response, dict) and ("error" in response or "data" in response)
        if not healthy:
            raise SandboxError("Indicator worker returned no valid result")
        if "error" in response:
            raise SandboxError(response["error"])
        return response["data"]
    finally:
        try:
            if worker:
                worker.jobs += 1
                if healthy and pool and not pool.closing and worker.jobs < 100:
                    pool.idle.append(worker)
                else:
                    await stop(worker.process)
        finally:
            slots.release()


def worker_main():
    while line := sys.stdin.buffer.readline(INPUT_LIMIT + 2):
        if len(line) > INPUT_LIMIT + 1 or not line.endswith(b"\n"):
            return
        try:
            request = json.loads(line)
            response = {"data": evaluate(**request)}
        except (SandboxError, ValueError, TypeError, OverflowError) as exc:
            response = {"error": str(exc)[:300]}
        result = json.dumps(response, ensure_ascii=True, allow_nan=False)
        if len(result) >= OUTPUT_LIMIT:
            result = '{"error":"Indicator output exceeds the worker limit"}'
        print(result, flush=True)
