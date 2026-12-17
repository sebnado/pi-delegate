"""Offline tests for routing and the native checkout/patch lifecycle."""

import hashlib
import json
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

import local_agent
import rpc_loop
import transport
from filelock import FileLock


class Connection:
    def __init__(self, host, *args, **kwargs):
        self.host = host
        self.sock = self
        self.closed = False

    def connect(self):
        if self.host == "offline":
            raise ConnectionRefusedError

    def getpeercert(self, binary_form):
        return self.host.encode()

    def settimeout(self, n):
        pass

    def close(self):
        self.closed = True


class TestLocal(unittest.TestCase):
    def test_worker_access_is_fixed_at_dispatch(self):
        with tempfile.TemporaryDirectory() as d, patch.object(local_agent, "ROOT", Path(d)):
            cfg = dict(project="example", repo=str(Path(d) / "parent repo"))
            with patch.object(local_agent, "probe"), patch.object(local_agent, "git"), patch.object(local_agent, "schedule"):
                for trusted in (False, True):
                    expected = "trusted" if trusted else "sandbox"
                    with patch.object(local_agent, "TRUSTED_LAUNCH", trusted):
                        result = local_agent.dispatch(cfg, dict(
                            action="start", base="HEAD", model="q5", message="work",
                            access="sandbox" if trusted else "trusted",
                        ))
                    self.assertEqual(result["access"], expected)
                    job = Path(result["worktree"]).parent
                    meta = local_agent.read(job / "meta")
                    with patch.object(local_agent, "TRUSTED_LAUNCH", not trusted):
                        args = local_agent.worker_options(meta, "sandbox.ts")
                        self.assertEqual("--no-builtin-tools" in args, not trusted)
                        self.assertEqual("sandbox.ts" in args, not trusted)
                        if trusted:
                            self.assertIn("trusted.ts", args)
                            self.assertIn(cfg["repo"], args[-1])
                            for action in ("steer", "resume", "follow_up"):
                                with self.assertRaisesRegex(ValueError, "pi --trusted"):
                                    local_agent.send(job, dict(action=action, message="work"))
                        else:
                            reply = local_agent.send(job, dict(action="resume", message="work"))
                            self.assertEqual(reply["access"], "sandbox")
            self.assertIn("--no-builtin-tools", local_agent.worker_options({}, "sandbox.ts"))
            meta = dict(access="yolo", repo="repo")
            args = local_agent.worker_options(meta, "sandbox.ts")
            self.assertNotIn("trusted.ts", args)
            self.assertNotIn("--no-builtin-tools", args)
            local_agent.save(job / "meta", meta)
            with patch.object(local_agent, "TRUSTED_LAUNCH", True):
                with self.assertRaisesRegex(ValueError, "pi --yolo"):
                    local_agent.send(job, dict(action="resume", message="test"))

    @patch("transport.http.client.HTTPSConnection", Connection)
    def test_route_order(self):
        cfg = dict(
            pin=hashlib.sha256(b"valid").hexdigest(),
            endpoints=["https://offline:1", "https://wrong:8000", "https://valid:9010"],
        )
        self.assertEqual(transport.connect(cfg)[1], cfg["endpoints"][2])
        with self.assertRaises(ConnectionError):
            transport.connect(dict(cfg, endpoints=cfg["endpoints"][:2]))
        with self.assertRaises(ValueError):
            transport.connect(dict(cfg, endpoints=["http://valid:443"]))

    def test_multiple_projects(self):
        with (
            tempfile.TemporaryDirectory() as d,
            patch.object(local_agent, "ROOT", Path(d) / "client"),
        ):
            jobs = []
            for name in ("one", "two"):
                repo = Path(d) / name / "same name"
                subprocess.check_call(["git", "init", "-q", str(repo)])
                local_agent.git(
                    repo,
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@localhost",
                    "commit",
                    "--allow-empty",
                    "-qm",
                    "base",
                )
                (repo / "sub").mkdir()
                cfg = local_agent.project_config({}, str(repo / "sub"))
                with (
                    patch.object(local_agent, "probe"),
                    patch.object(local_agent, "send", lambda j, q: j),
                ):
                    j = local_agent.dispatch(
                        cfg,
                        dict(action="start", model="iq4", message="test", base="HEAD"),
                    )
                jobs.append((cfg, j))
            self.assertNotEqual(jobs[0][0]["project"], jobs[1][0]["project"])
            self.assertEqual(len(local_agent.dispatch({}, dict(action="list"))), 2)
            for cfg, j in jobs:
                listed = local_agent.dispatch(cfg, dict(action="list"))
                self.assertEqual([x["job"] for x in listed], [j.name])
                self.assertEqual(local_agent.find_job(j.name)["repo"], cfg["repo"])
                local_agent.git(cfg["repo"], "worktree", "remove", str(j / "work"))
            with self.assertRaisesRegex(ValueError, "different project"):
                local_agent.find_job(jobs[0][1].name, jobs[1][0]["repo"])
            with self.assertRaisesRegex(ValueError, "absolute"):
                local_agent.project_config({}, ".")

    def test_patch(self):
        with (
            tempfile.TemporaryDirectory() as d,
            patch.object(local_agent, "ROOT", Path(d)),
        ):
            repo = Path(d) / "repo with spaces"
            subprocess.check_call(["git", "init", "-q", str(repo)])

            def git(*args):
                return local_agent.git(repo, *args)

            (repo / "code").write_text("base\n")
            git("add", "code")
            git(
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@localhost",
                "commit",
                "-qm",
                "init",
            )
            (repo / "code").write_text("uncommitted\n")
            cfg = dict(project="test", repo=str(repo))
            q = dict(
                action="start",
                model="iq4",
                message="work",
                base=git("rev-parse", "HEAD").decode().strip(),
            )
            with (
                patch.object(local_agent, "probe"),
                patch.object(local_agent, "send", lambda j, q: j),
            ):
                j = local_agent.dispatch(cfg, q)
            self.assertEqual((j / "work/code").read_text(), "base\n")
            (j / "work/new").write_text("hello\n")
            result = local_agent.dispatch(cfg, dict(action="patch", job=j.name))
            import base64

            diff = base64.b64decode(result["patch"])
            self.assertIn(b"+hello", diff)
            self.assertEqual((repo / "code").read_text(), "uncommitted\n")
            self.assertFalse((repo / "new").exists())
            git("worktree", "remove", "--force", str(j / "work"))


    def test_pump_attention_state(self):
        class Stdin:
            def __init__(self):
                self.lines = []

            def write(self, text):
                self.lines.append(text)

            def flush(self):
                pass

        class Stdout:
            def __init__(self, lines):
                self.lines = lines

            def __iter__(self):
                yield from self.lines
                threading.Event().wait(5)

        class Proc:
            def __init__(self, messages):
                self.stdin = Stdin()
                self.stdout = Stdout(
                    [json.dumps(dict(type=t, **kw)) + "\n" for t, kw in messages]
                )

        def run(messages):
            with tempfile.TemporaryDirectory() as d:
                j = Path(d)
                saved = {}
                events = []
                proc = Proc(messages)

                def save(p, obj):
                    saved[p.name] = obj

                def event(job, kind, text):
                    events.append((kind, text))

                rpc_loop.pump(
                    j,
                    proc,
                    "q5",
                    lambda _path: nullcontext(),
                    lambda _p: {},
                    save,
                    event,
                )
                return saved, events

        blocked = [
            ("agent_start", {}),
            (
                "tool_execution_start",
                {
                    "toolName": "report",
                    "args": {"message": "Pick A or B", "blocked": True},
                },
            ),
            (
                "message_end",
                {
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "blocked"}],
                    }
                },
            ),
            ("agent_end", {}),
        ]
        saved, events = run(blocked)
        self.assertEqual(saved.get("state"), "needs_input")
        self.assertIn(("report", "Pick A or B"), events)
        saved, events = run([
            ("agent_start", {}),
            ("extension_ui_request", {"method":"notify", "message":"PI_HARNESS_REVIEW write requires approval"}),
            ("tool_execution_start", {"toolName": "bash", "args": {"command": "ls"}}),
        ])
        self.assertEqual(saved["state"], "needs_input")
        self.assertTrue(any(k=="report" and "write requires approval" in t for k,t in events))
        self.assertTrue(any(kind == "attention" for kind, _ in events))
        self.assertNotIn(("bash", "ls"), events)

        saved, _ = run(
            [
                ("agent_start", {}),
                ("tool_execution_start", {"toolName": "report", "args": {"message": "ok"}}),
                ("agent_end", {}),
            ]
        )
        self.assertEqual(saved.get("state"), "done")

        saved, _ = run(
            [
                ("agent_start", {}),
                (
                    "message_end",
                    {
                        "message": {
                            "role": "assistant",
                            "content": [{"type": "text", "text": "boom"}],
                            "stopReason": "error",
                            "errorMessage": "boom",
                        }
                    },
                ),
                ("agent_end", {}),
            ]
        )
        self.assertEqual(saved.get("state"), "failed")

        saved, _ = run(
            [
                ("agent_start", {}),
                (
                    "message_end",
                    {
                        "message": {
                            "role": "assistant",
                            "content": [{"type": "text", "text": "one"}],
                            "usage": {
                                "input": 100,
                                "output": 50,
                                "reasoning": 10,
                                "cacheRead": 5,
                                "totalTokens": 155,
                            },
                            "durationMs": 1000,
                        }
                    },
                ),
                (
                    "message_end",
                    {
                        "message": {
                            "role": "assistant",
                            "content": [{"type": "text", "text": "two"}],
                            "usage": {
                                "input": 20,
                                "output": 30,
                                "reasoning": 4,
                                "cacheRead": 80,
                                "totalTokens": 130,
                            },
                            "durationMs": 1000,
                        }
                    },
                ),
                ("agent_end", {}),
            ]
        )
        usage = saved["usage.json"]
        self.assertEqual(usage["requests"], 2)
        self.assertEqual(usage["input"], 120)
        self.assertEqual(usage["output"], 80)
        self.assertEqual(usage["reasoning"], 14)
        self.assertEqual(usage["cacheRead"], 85)
        self.assertEqual(usage["totalTokens"], 285)
        self.assertEqual(usage["durationMs"], 2000)
        self.assertEqual(usage["outputTps"], 40.0)

    def test_wait(self):
        with (
            tempfile.TemporaryDirectory() as d,
            patch.object(local_agent, "ROOT", Path(d)),
        ):
            project = "test"
            job = "123456789abc"
            j = Path(d) / "jobs" / project / job
            j.mkdir(parents=True)
            (j / "meta").write_text(
                json.dumps(dict(repo=d, project=project, model="q5"))
            )
            cfg = dict(project=project, repo=d)
            empty = local_agent.dispatch(cfg, dict(action="wait", jobs=None, wait=5))
            self.assertEqual(empty["jobs"], [])
            self.assertFalse(empty["timed_out"])
            (j / "state").write_text(json.dumps("needs_input"))
            result = local_agent.dispatch(
                cfg, dict(action="wait", jobs=[job], wait=1)
            )
            self.assertEqual(result["jobs"][0]["state"], "needs_input")
            self.assertEqual(result["attention"], [job])
            self.assertFalse(result["timed_out"])

            with FileLock(str(j / "live.lock")):
                (j / "state").write_text(json.dumps("running"))
                result = local_agent.dispatch(
                    cfg, dict(action="wait", jobs=[job], wait=0)
                )
                self.assertEqual(result["jobs"][0]["state"], "running")
                self.assertTrue(result["timed_out"])

                def finish():
                    time.sleep(0.4)
                    (j / "state").write_text(json.dumps("done"))

                thread = threading.Thread(target=finish)
                thread.start()
                start = time.monotonic()
                result = local_agent.dispatch(
                    cfg, dict(action="wait", jobs=[job], wait=5)
                )
                elapsed = time.monotonic() - start
                thread.join()
                self.assertEqual(result["attention"], [job])
                self.assertFalse(result["timed_out"])
                self.assertLess(elapsed, 3)

    def test_scheduler_and_dependencies(self):
        with (
            tempfile.TemporaryDirectory() as d,
            patch.object(local_agent, "ROOT", Path(d)),
            patch.object(local_agent, "spawn_worker") as spawn,
        ):
            started = []
            spawn.side_effect = lambda j: started.append(j.name)
            project = "proj"
            folder = Path(d) / "jobs" / project

            def make(job, model="q5", deps=None, st=None):
                j = folder / job
                (j / "work").mkdir(parents=True)
                (j / "meta").write_text(
                    json.dumps(
                        dict(
                            repo=d,
                            project=project,
                            model=model,
                            depends_on=deps or [],
                        )
                    )
                )
                if st is not None:
                    (j / "state").write_text(json.dumps(st))
                return j

            j1 = make("100000000001")
            j2 = make("100000000002")
            j3 = make("100000000003", model="iq4")
            r = local_agent.send(j1, dict(action="start", message="one"))
            self.assertEqual(r["state"], "starting")
            self.assertEqual(started, [j1.name])
            r = local_agent.send(j2, dict(action="start", message="two"))
            self.assertEqual(r["state"], "queued")
            r = local_agent.send(
                j3, dict(action="start", message="three", priority=5)
            )
            self.assertEqual(r["state"], "queued")
            self.assertEqual(started, [j1.name])

            (j1 / "state").write_text(json.dumps("done"))
            local_agent.schedule()
            self.assertEqual(started, [j1.name, j3.name])
            self.assertEqual(local_agent.state(j2), "queued")

            (j3 / "state").write_text(json.dumps("done"))
            local_agent.schedule()
            self.assertEqual(started[-1], j2.name)
            self.assertEqual(local_agent.state(j2), "starting")

            # Model affinity: prefer the model that ran last when priorities tie.
            j5 = make("100000000005", model="q5")
            j6 = make("100000000006", model="iq4")
            local_agent.send(j5, dict(action="start", message="five"))
            local_agent.send(j6, dict(action="start", message="six"))
            (j2 / "state").write_text(json.dumps("done"))
            local_agent.schedule()
            self.assertEqual(started[-1], j5.name)
            self.assertEqual(local_agent.state(j6), "queued")

            # Cancelling a queued job removes it without spawning a worker.
            r = local_agent.send(j6, dict(action="cancel"))
            self.assertEqual(r["state"], "cancelled")
            self.assertFalse((j6 / "queue").exists())
            (j5 / "state").write_text(json.dumps("done"))

            # Dependencies: ready when done, blocked on failure.
            dep_ok = make("10000000000a", st="done")
            dep_bad = make("10000000000b", st="failed")
            child_ok = make("10000000000c", deps=[dep_ok.name])
            child_bad = make("10000000000d", deps=[dep_bad.name])
            r = local_agent.send(child_ok, dict(action="start", message="child ok"))
            self.assertEqual(r["state"], "starting")
            self.assertEqual(started[-1], child_ok.name)
            (child_ok / "state").write_text(json.dumps("done"))
            count = len(started)
            r = local_agent.send(
                child_bad, dict(action="start", message="child bad")
            )
            self.assertEqual(r["state"], "blocked")
            self.assertEqual(len(started), count)
            events = (child_bad / "events").read_text()
            self.assertIn("blocked: dependency", events)
            waited = local_agent.dispatch(
                dict(project=project, repo=d),
                dict(action="wait", jobs=[child_bad.name], wait=0),
            )
            self.assertEqual(waited["attention"], [child_bad.name])

            # Context composition and repository instructions.
            work = Path(d) / "repo" / "work"
            work.mkdir(parents=True)
            (work / "AGENTS.md").write_text("Run the tests.\n")
            ins = local_agent.worktree_instructions(work)
            self.assertIn("Run the tests.", ins)
            prompt = local_agent.compose_prompt("Do it", "parent note", ins)
            self.assertIn("<parent_context>\nparent note", prompt)
            self.assertIn("<repo_instructions>", prompt)
            self.assertTrue(prompt.endswith("Do it"))


if __name__ == "__main__":
    unittest.main()
