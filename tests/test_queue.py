import json
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from orpheus_orchestration import Queue
from orpheus_orchestration.runner import run


def emit(**reply):
    return [sys.executable, "-c", f"print({json.dumps(reply)!r})"]


class Tests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "state.sqlite"
        self.now = 1000
        self.q = Queue(self.path, clock=lambda: self.now)

    def claim(self):
        return self.q.claim(["alpha", "beta"])

    def tasks(self):
        return self.q.status()["tasks"]

    def test_idle_and_active(self):
        for i in range(7):
            self.q.add(str(i), "Inspect")
        first = self.claim()
        self.assertIsNone(self.claim())
        self.now += 1800
        rest = [self.claim() for _ in range(3)]
        self.assertEqual([t["worker"] for t in rest], ["beta", "alpha", "beta"])
        self.assertIsNone(self.claim())
        self.q.signal("active")
        for t in rest:
            self.q.finish(t, "done", "Tested")
        self.assertIsNone(self.claim())
        self.q.finish(first, "done", "Tested")
        self.assertIsNotNone(self.claim())

    def test_multiple_dispatchers(self):
        self.q.signal("away")
        for i in range(24):
            self.q.add(str(i // 3), "Check")
        with ThreadPoolExecutor(10) as pool:
            jobs = list(pool.map(lambda _: Queue(self.path).claim(["x"]), range(16)))
        claimed = [j for j in jobs if j]
        self.assertEqual(len(claimed), 4)
        self.assertEqual(len({j["project"] for j in claimed}), 4)

    def test_handoff_and_checkpoint(self):
        self.q.add("shop", "Check", 10)
        self.q.add("docs", "Check")
        job = self.claim()
        self.q.signal("hold", "shop")
        self.q.finish(job, "more", "Step 1", "marker")
        q = Queue(self.path)
        next_job = q.claim(["a"])
        self.assertEqual(next_job["project"], "docs")
        q.finish(next_job, "done", "OK")
        self.assertIsNone(q.claim(["a"]))
        q.signal("release", "shop")
        self.assertEqual(q.claim(["b"])["checkpoint"], "marker")

    def test_no_duplicate_after_interrupt(self):
        t = self.q.add("api", "Verify")
        old = self.claim()
        self.now += 6000
        self.assertIsNone(self.claim())
        with self.assertRaises(ValueError):
            self.q.resolve(t, "retry", "Stopped", stopped_claim="stale")
        self.q.resolve(t, "retry", "Stopped", stopped_claim=old["claim"])
        new = self.claim()
        with self.assertRaises(ValueError):
            self.q.finish(old, "done", "Late result")
        self.q.finish(new, "done", "Verified")

    def test_review_blocks_project(self):
        t = self.q.add("api", "Test")
        self.q.add("api", "Run")
        self.q.add("docs", "Review")
        self.q.finish(self.claim(), "review", "Check filesystem")
        self.assertEqual(self.claim()["project"], "docs")
        self.q.signal("away")
        self.assertIsNone(self.claim())
        self.q.resolve(t, "done", "Verified")
        self.assertEqual(self.claim()["project"], "api")

    def test_pause_and_decision(self):
        t = self.q.add("docs", "Check")
        self.q.signal("pause")
        self.q.signal("away")
        self.assertIsNone(self.claim())
        self.q.signal("resume")
        self.q.finish(self.claim(), "waiting", "Need format", "draft")
        self.assertIsNone(self.claim())
        self.q.resolve(t, "retry", "Markdown")
        job = self.claim()
        self.assertEqual((job["checkpoint"], job["decision"]), ("draft", "Markdown"))
        self.assertIn("Need format", [r["note"] for r in self.q.history()])

    def test_failover_and_cooldown(self):
        self.q.add("docs", "Check")
        run(
            self.q,
            {"a": ["./missing"], "b": emit(outcome="done", note="OK")},
            drain=True,
        )
        self.assertEqual(self.tasks()[0]["state"], "done")
        self.assertEqual(self.tasks()[0]["worker"], "b")
        self.assertEqual(len(self.q.status()["cooling_down"]), 1)
        self.now += 300
        self.assertFalse(self.q.status()["cooling_down"])

    def test_errors_are_not_replayed(self):
        for i, cmd in enumerate(
            [
                emit(outcome="more", note="No checkpoint"),
                emit(outcome="unknown"),
                [sys.executable, "-c", "raise SystemExit(1)"],
                [sys.executable, "-c", "import time; time.sleep(2)"],
            ]
        ):
            self.q.add(str(i), "Test")
            run(self.q, {"a": cmd}, drain=True, timeout=0.5)
            self.assertEqual(self.tasks()[-1]["state"], "review")

    def test_bound_continuations(self):
        task = self.q.add("docs", "Check")
        for i in range(10):
            self.q.finish(self.claim(), "more", "Another step", str(i))
        self.assertIsNone(self.claim())
        self.q.resolve(task, "retry", "Continue")
        self.assertEqual(self.claim()["checkpoint"], "9")

    def test_preserve_decision_on_failover(self):
        t = self.q.add("shop", "Check")
        self.q.finish(self.claim(), "waiting", "What scope?")
        self.q.resolve(t, "retry", "Read only")
        self.q.finish(self.claim(), "unavailable", "Offline")
        job = self.claim()
        self.assertEqual(job["decision"], "Read only")
        self.q.finish(job, "more", "Report started", "finding")
        self.assertEqual(self.claim()["decision"], "Read only")
