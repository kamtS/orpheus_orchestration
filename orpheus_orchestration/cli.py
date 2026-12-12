"""Command line control for a single local queue."""

import argparse
import json
import shlex
import signal
import sys
import tempfile
import threading
from pathlib import Path

from .queue import Queue
from .runner import run, step


def demo():
    with tempfile.TemporaryDirectory() as tmp:
        q = Queue(Path(tmp) / "demo.sqlite")
        for project in ["store", "docs", "api", "search", "website", "billing"]:
            q.add(project, "Check the sample project")
        q.signal("hold", "store")
        # Exercise the same JSON subprocess boundary used by real integrations.
        echo = [
            sys.executable,
            "-c",
            """
import json, sys
job = json.load(sys.stdin)
print(json.dumps(dict(outcome='done', note='Sample checked ' + job['project'])))
""",
        ]
        for action in ["active", "away", "release"]:
            q.signal(action, "store" if action == "release" else None)
            status = q.status()
            jobs = []
            while job := q.claim(["sample"]):
                jobs.append(job)
            names = ", ".join(j["project"] for j in jobs)
            print(f"{action:8} | limit {status['limit']} | {names}")
            for job in jobs:
                step(q, job, echo, timeout=10)
        if any(j["state"] != "done" for j in q.status()["tasks"]):
            raise RuntimeError("Demo failed")
        print("6 sample tasks completed. No queue saved.")


def main():
    parser = argparse.ArgumentParser(prog="orpheus")
    parser.add_argument("--db", default="~/.orpheus/queue.sqlite")
    commands = parser.add_subparsers(required=True, dest="action")
    for action in ["demo", "active", "away", "pause", "resume", "status", "history"]:
        commands.add_parser(action)
    for action in ["hold", "release", "add"]:
        p = commands.add_parser(action)
        p.add_argument("project")
        if action == "add":
            p.add_argument("goal")
            p.add_argument("--priority", type=int, default=0)
    p = commands.add_parser("resolve")
    p.add_argument("task", type=int)
    p.add_argument("decision", choices=["retry", "done"])
    p.add_argument("note")
    p.add_argument(
        "--stopped-claim", help="Only after confirming the old worker has stopped"
    )
    p = commands.add_parser("run")
    p.add_argument("--worker", action="append", required=True, metavar="NAME=COMMAND")
    p.add_argument("--timeout", type=int, default=300, help="Seconds per step")
    p.add_argument(
        "--drain", action="store_true", help="Exit when no more work is eligible"
    )
    args = parser.parse_args()
    if args.action == "demo":
        return demo()
    queue = Queue(args.db)
    try:
        if args.action == "add":
            print(queue.add(args.project, args.goal, args.priority))
        elif args.action == "run":
            workers = {}
            for spec in args.worker:
                name, _, command = spec.partition("=")
                argv = shlex.split(command)
                if not name.strip() or not argv or name in workers or args.timeout <= 0:
                    parser.error(
                        "Use unique NAME=COMMAND workers and a positive timeout"
                    )
                workers[name] = argv
            stop = threading.Event()
            for sig in (signal.SIGINT, signal.SIGTERM):
                signal.signal(sig, lambda *_: stop.set())
            run(
                queue,
                workers,
                timeout=args.timeout,
                drain=args.drain,
                stopping=stop.is_set,
            )
        elif args.action in ("status", "history"):
            result = queue.status() if args.action == "status" else queue.history()
            print(json.dumps(result, indent=2))
        elif args.action == "resolve":
            queue.resolve(
                args.task, args.decision, args.note, stopped_claim=args.stopped_claim
            )
        else:
            queue.signal(args.action, getattr(args, "project", None))
            print(json.dumps(queue.status(), indent=2))
    except ValueError as exc:
        parser.error(str(exc))
