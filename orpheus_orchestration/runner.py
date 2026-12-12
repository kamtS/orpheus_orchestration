"""Run one bounded step per child process, then check the queue again."""

import json
import os
import signal
import subprocess
import tempfile
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait


def step(queue, job, command, timeout):
    request = {
        k: job[k]
        for k in ("id", "project", "goal", "checkpoint", "note", "decision", "steps")
    }
    try:
        with tempfile.TemporaryFile() as output:
            with subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=output,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            ) as process:
                try:
                    process.communicate(json.dumps(request).encode(), timeout=timeout)
                except subprocess.TimeoutExpired:
                    if os.name == "posix":
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    else:
                        process.kill()
                    raise
                if process.returncode:
                    raise subprocess.CalledProcessError(process.returncode, command)
            output.seek(0)
            raw = output.read(65537)
    except FileNotFoundError:
        queue.finish(job, "unavailable", "Executable missing")
        return
    except (OSError, subprocess.SubprocessError) as exc:
        queue.finish(
            job, "review", f"{type(exc).__name__}. Inspect work before retrying"
        )
        return
    try:
        if len(raw) > 65536:
            raise ValueError
        reply = json.loads(raw)
        if not isinstance(reply, dict):
            raise TypeError
        queue.finish(job, reply["outcome"], reply["note"], reply.get("checkpoint"))
    except (KeyError, TypeError, ValueError, RecursionError):
        queue.finish(job, "review", "Invalid response. Inspect work before retrying")


def run(queue, commands, *, drain=False, timeout=300, poll=1, stopping=lambda: False):
    """Stop admitting work on shutdown. Let current steps finish."""
    pending = set()
    with ThreadPoolExecutor(max_workers=4) as pool:
        while not stopping():
            while len(pending) < 4 and not stopping():
                job = queue.claim(commands)
                if not job:
                    break
                pending.add(
                    pool.submit(step, queue, job, commands[job["worker"]], timeout)
                )
            if pending:
                completed, pending = wait(
                    pending, timeout=poll, return_when=FIRST_COMPLETED
                )
                for future in completed:
                    future.result()
            elif drain:
                return
            else:
                time.sleep(poll)
        for future in pending:
            future.result()
