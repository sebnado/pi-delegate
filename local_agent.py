"""Local job controller. A separate process owns each Pi RPC session."""

import base64
import json
import os
import re
import subprocess as sp
import sys
import time
import uuid
from pathlib import Path

from filelock import FileLock, Timeout

from rpc_loop import pump
from transport import probe, proxy

ROOT = Path(__file__).resolve().parent


def lock(path):
    return FileLock(str(path), timeout=10)


def read(p):
    return json.loads(p.read_text(encoding="utf-8"))


def save(p, obj):
    tmp = p.with_name(uuid.uuid4().hex + ".tmp")
    tmp.write_text(json.dumps(obj), encoding="utf-8")
    for attempt in range(20):
        try:
            tmp.replace(p)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.05)


def event(j, kind, text):
    with lock(j / "events.lock"), (j / "events").open("a", encoding="utf-8") as f:
        f.write(json.dumps([int(time.time()), kind, str(text)[:6000]]) + "\n")


def state(j):
    s = read(j / "state") if (j / "state").exists() else "new"
    if s in ("starting", "running"):
        try:
            with FileLock(str(j / "live.lock"), timeout=0):
                if s == "running" or time.time() - (j / "state").stat().st_mtime > 20:
                    return "interrupted"
        except Timeout:
            pass
    return s


def git(repo, *args, **kwargs):
    return sp.check_output(["git", "-C", str(repo), *args], stderr=sp.PIPE, **kwargs)


def send(j, q):
    with lock(j / "send.lock"):
        active = state(j) in ("running", "starting")
        if q["action"] == "cancel":
            if not active:
                return dict(job=j.name, state=state(j))
            cmd = {"type": "abort"}
        else:
            if not q["message"].strip():
                raise ValueError("Empty task")
            cmd = dict(
                type="prompt",
                message=q["message"],
                streamingBehavior="followUp" if q["action"] == "follow_up" else "steer",
            )
        cmd["id"] = uuid.uuid4().hex[:10]
        save(j / (str(time.time_ns()) + ".cmd"), cmd)
        if not active:
            save(j / "state", "starting")
            opts = (
                dict(creationflags=sp.DETACHED_PROCESS | sp.CREATE_NEW_PROCESS_GROUP)
                if os.name == "nt"
                else dict(start_new_session=True)
            )
            with (j / "stderr").open("ab") as log:
                sp.Popen(
                    [sys.executable, str(ROOT / "local_agent.py"), str(j)],
                    cwd=j,
                    stdin=sp.DEVNULL,
                    stdout=log,
                    stderr=log,
                    **opts,
                )
        return dict(
            job=j.name, request=cmd["id"], state=state(j), worktree=str(j / "work")
        )


def dispatch(cfg, q):
    folder = ROOT / "jobs" / cfg["project"]
    folder.mkdir(parents=True, exist_ok=True)
    action = q["action"]
    if action == "list":
        return [
            dict(job=p.parent.name, **read(p), state=state(p.parent))
            for p in folder.glob("*/meta")
        ]
    if action == "start":
        probe(cfg)
        j = folder / uuid.uuid4().hex[:12]
        j.mkdir()
        git(cfg["repo"], "worktree", "add", "--detach", str(j / "work"), q["base"])
        save(j / "meta", dict(model=q["model"], base=q["base"], project=cfg["project"]))
        return send(j, q)
    if not re.fullmatch("[0-9a-f]{12}", q["job"]):
        raise ValueError("Invalid job")
    j = folder / q["job"]
    if not (j / "meta").is_file():
        raise ValueError("Unknown job for this project")
    if action == "inspect":
        end = time.monotonic() + min(40, q.get("wait", 0))
        while True:
            s = state(j)
            with lock(j / "events.lock"):
                lines = (
                    (j / "events").read_text(encoding="utf-8").splitlines()
                    if (j / "events").exists()
                    else []
                )
            i = q.get("cursor", 0)
            i = min(len(lines), max(0, i if i >= 0 else len(lines) + i))
            page = lines[i : i + 12]
            if page or s not in ("starting", "running") or time.monotonic() >= end:
                return dict(
                    job=j.name,
                    **read(j / "meta"),
                    state=s,
                    worktree=str(j / "work"),
                    cursor=i + len(page),
                    total=len(lines),
                    events=[json.loads(x) for x in page],
                )
            time.sleep(0.35)
    if action == "patch":
        with lock(j / "send.lock"):
            if state(j) in ("starting", "running"):
                raise ValueError("Wait for the job to finish")
            env = dict(os.environ, GIT_INDEX_FILE=str(j / "review-index"))
            base = read(j / "meta")["base"]
            git(j / "work", "read-tree", base, env=env)
            git(j / "work", "add", "-A", ".", env=env)
            patch = git(
                j / "work",
                "diff",
                "--cached",
                "--no-ext-diff",
                "--binary",
                base,
                env=env,
            )
            if len(patch) > 16 * 1024**2:
                raise ValueError("Patch too large, inspect worktree directly")
            return dict(base=base, patch=base64.b64encode(patch).decode())
    return send(j, q)


def worker(j):
    with lock(j / "live.lock"):
        proc = None
        try:
            cfg = read(ROOT / "client.json")
            meta = read(j / "meta")
            mid = meta["model"]
            if cfg["project"] != meta["project"]:
                raise ValueError("Project changed. Re-register the original project.")
            save(j / "state", "running")
            with proxy(cfg, lambda ep: event(j, "route", ep)) as (base, key):
                provider = dict(
                    api="openai-completions",
                    baseUrl=base,
                    apiKey="$PI_LOCAL_KEY",
                    compat=dict(
                        supportsDeveloperRole=False,
                        supportsReasoningEffort=mid != "flash",
                    ),
                    models=[
                        dict(
                            id=mid,
                            name=mid,
                            reasoning=True,
                            input=["text"],
                            contextWindow=262144,
                            maxTokens=32768,
                            cost=dict(input=0, output=0, cacheRead=0, cacheWrite=0),
                        )
                    ],
                )
                save(j / "models.json", dict(providers=dict(delegate=provider)))
                env = dict(
                    os.environ,
                    PYTHONDONTWRITEBYTECODE="1",
                    PI_CODING_AGENT_DIR=str(j),
                    PI_LOCAL_KEY=key,
                    PATH=str(Path(cfg["node"]).parent)
                    + os.pathsep
                    + os.environ["PATH"],
                )
                if cfg.get("bash"):
                    save(j / "settings.json", dict(shellPath=cfg["bash"]))
                proc = sp.Popen(
                    [
                        cfg["node"],
                        cfg["pi"],
                        "--mode",
                        "rpc",
                        "--offline",
                        "--no-mcp",
                        "--no-skills",
                        "--no-extensions",
                        "--no-context-files",
                        "-e",
                        str(ROOT / "report.ts"),
                        "--session",
                        str(j / "session.jsonl"),
                        "--model",
                        "delegate/" + mid,
                        "--thinking",
                        "high",
                        "--tools",
                        "read,edit,write,bash,report",
                        "--append-system-prompt",
                        "Work only inside this detached Git worktree. Never modify the parent checkout, access credentials, push, commit, or install packages. Report important progress and blockers with report. Run relevant tests and summarize results.",
                    ],
                    env=env,
                    cwd=j / "work",
                    stdin=sp.PIPE,
                    stdout=sp.PIPE,
                    encoding="utf-8",
                    errors="replace",
                )
                pump(j, proc, mid, lock, read, save, event)
        except Exception as exc:
            event(j, "error", str(exc))
            save(j / "state", "failed")
        finally:
            if proc:
                proc.stdin.close()
                try:
                    proc.wait(4)
                except sp.TimeoutExpired:
                    proc.terminate()


if __name__ == "__main__":
    worker(Path(sys.argv[1]))
