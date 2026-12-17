"""Local job controller. A separate process owns each Pi RPC session."""

import base64
import hashlib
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
    env = dict(kwargs.pop("env", os.environ), GIT_TERMINAL_PROMPT="0")
    return sp.check_output(
        ["git", "-C", str(repo), *args],
        stderr=sp.PIPE,
        stdin=sp.DEVNULL,
        timeout=60,
        env=env,
        **kwargs,
    )


def project_config(cfg, project):
    """Resolve one request without changing the shared MCP configuration."""
    path = Path(project)
    if not path.is_absolute():
        raise ValueError("Pass an absolute path in the current Git project")
    try:
        repo = Path(
            git(path.resolve(strict=True), "rev-parse", "--show-toplevel")
            .decode()
            .strip()
        ).resolve()
    except (OSError, sp.CalledProcessError) as exc:
        raise ValueError("Choose a local Git working directory") from exc
    if repo == ROOT or repo in ROOT.parents or ROOT in repo.parents:
        raise ValueError("Use the original checkout outside the Pi installation")
    key = hashlib.sha256(str(repo).encode()).hexdigest()[:24]
    return dict(cfg, repo=str(repo), project=key)


def find_job(job, project=None):
    if not re.fullmatch("[0-9a-f]{12}", job):
        raise ValueError("Invalid job")
    paths = list((ROOT / "jobs").glob(f"*/{job}/meta"))
    if len(paths) != 1:
        raise ValueError("Unknown or ambiguous job ID")
    meta = read(paths[0])
    if not meta.get("repo") or meta["project"] != paths[0].parent.parent.name:
        raise ValueError(
            "Missing job origin. Run setup again to upgrade legacy sessions."
        )
    if project is not None and Path(meta["repo"]) != Path(
        project_config({}, project)["repo"]
    ):
        raise ValueError("This job belongs to a different project")
    return meta


def validate_worktree(j, meta):
    def common(directory):
        return Path(
            git(directory, "rev-parse", "--path-format=absolute", "--git-common-dir")
            .decode()
            .strip()
        ).resolve()

    if not (j / "work" / ".git").is_file() or common(j / "work") != common(
        meta["repo"]
    ):
        raise ValueError("Job worktree does not match its original repository")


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
    if q["action"] == "list" and not cfg.get("project"):
        return [
            dict(job=p.parent.name, **read(p), state=state(p.parent))
            for p in (ROOT / "jobs").glob("*/*/meta")
        ]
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
        save(
            j / "meta",
            dict(
                model=q["model"],
                base=q["base"],
                project=cfg["project"],
                repo=cfg["repo"],
            ),
        )
        return send(j, q)
    if not re.fullmatch("[0-9a-f]{12}", q["job"]):
        raise ValueError("Invalid job")
    j = folder / q["job"]
    if not (j / "meta").is_file():
        raise ValueError("Unknown job for this project")
    meta = read(j / "meta")
    if meta["project"] != cfg["project"] or Path(meta["repo"]) != Path(cfg["repo"]):
        raise ValueError("Job belongs to a different project")
    if action not in ("inspect", "cancel"):
        validate_worktree(j, meta)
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
            validate_worktree(j, meta)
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
