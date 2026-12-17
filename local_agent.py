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
# Only the launcher selects this mode. Never accept it from MCP arguments.
# Consume it here so a scheduler cannot pass its own authority to a child.
_launch = os.environ.pop("PI_HARNESS_TRUSTED_WORKERS", "")
TRUSTED_LAUNCH = _launch == "1"
YOLO_LAUNCH = _launch == "yolo"
TERMINAL = ("done", "failed", "cancelled", "interrupted", "needs_input", "blocked")
ACTIVE = ("starting", "running", "queued", "waiting")
BAD_DEPENDENCY = ("failed", "cancelled", "interrupted", "needs_input", "blocked")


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
                    save(j / "state", "interrupted")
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
    return common(meta["repo"])


def compose_prompt(message, context="", instructions=""):
    parts = []
    ctx = str(context or "").strip()
    if ctx:
        if len(ctx) > 16000:
            ctx = ctx[:16000] + "\n...[truncated]"
        parts.append("<parent_context>\n" + ctx + "\n</parent_context>")
    ins = str(instructions or "").strip()
    if ins:
        if len(ins) > 24000:
            ins = ins[:24000] + "\n...[truncated]"
        parts.append("<repo_instructions>\n" + ins + "\n</repo_instructions>")
    parts.append(str(message))
    return "\n\n".join(parts)


def worktree_instructions(work):
    chunks = []
    for name in ("AGENTS.md", "CLAUDE.md"):
        p = Path(work) / name
        if not p.is_file():
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if text:
            chunks.append("## " + name + "\n" + text[:12000])
    return "\n\n".join(chunks)


def spawn_worker(j):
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


def schedule():
    jobs_root = ROOT / "jobs"
    jobs_root.mkdir(parents=True, exist_ok=True)
    with FileLock(str(jobs_root / "scheduler.lock"), timeout=10):
        jobs = [p.parent for p in jobs_root.glob("*/*/meta")]
        for j in jobs:
            if state(j) in ("starting", "running"):
                return
        try:
            last = read(jobs_root / "scheduler.json").get("model")
        except (OSError, ValueError):
            last = None
        eligible = []
        for j in jobs:
            with lock(j / "send.lock"):
                qfile = j / "queue"
                if not qfile.exists():
                    continue
                st = state(j)
                if st not in ("queued", "waiting", "blocked"):
                    qfile.unlink(missing_ok=True)
                    continue
                meta = read(j / "meta")
                deps = meta.get("depends_on") or []
                if deps:
                    project = j.parent
                    dep_states = {}
                    for dep in deps:
                        dep_dir = project / dep
                        dep_states[dep] = (
                            state(dep_dir)
                            if (dep_dir / "meta").is_file()
                            else "missing"
                        )
                    bad = next(
                        (
                            (dep, ds)
                            for dep, ds in dep_states.items()
                            if ds in BAD_DEPENDENCY or ds == "missing"
                        ),
                        None,
                    )
                    if bad:
                        if st != "blocked":
                            save(j / "state", "blocked")
                            event(
                                j,
                                "attention",
                                "blocked: dependency %s is %s" % bad,
                            )
                        continue
                    if not all(ds == "done" for ds in dep_states.values()):
                        if st == "blocked":
                            save(j / "state", "waiting")
                        continue
                    if st != "queued":
                        save(j / "state", "queued")
                elif st != "queued":
                    save(j / "state", "queued")
                try:
                    qmeta = read(qfile)
                except (OSError, ValueError):
                    qmeta = {}
                priority = int(qmeta.get("priority", 0) or 0)
                at = float(qmeta.get("at", 0) or 0)
                eligible.append(
                    (
                        -priority,
                        0 if meta.get("model") == last else 1,
                        at,
                        j.name,
                        j,
                    )
                )
        if not eligible:
            return
        eligible.sort()
        for item in eligible:
            j = item[-1]
            with lock(j / "send.lock"):
                if not (j / "queue").exists() or state(j) != "queued":
                    continue
                meta = read(j / "meta")
                (j / "queue").unlink(missing_ok=True)
                save(j / "state", "starting")
                save(
                    jobs_root / "scheduler.json",
                    dict(model=meta.get("model"), job=j.name, at=time.time()),
                )
                try:
                    spawn_worker(j)
                except Exception as exc:
                    event(j, "error", str(exc)[:500])
                    save(j / "state", "failed")
                return


def send(j, q):
    with lock(j / "send.lock"):
        meta = read(j / "meta")
        access = meta.get("access", "sandbox")
        if q["action"] != "cancel":
            if access == "trusted" and not (TRUSTED_LAUNCH or YOLO_LAUNCH):
                raise ValueError("Use pi --trusted to steer or resume this trusted worker.")
            if access == "yolo" and not YOLO_LAUNCH:
                raise ValueError("Only pi --yolo can steer or resume an unreviewed worker.")
        st = state(j)
        active = st in ("starting", "running")
        action = q["action"]
        if action == "cancel":
            if st in ("queued", "waiting", "blocked"):
                for p in j.glob("*.cmd"):
                    p.unlink(missing_ok=True)
                (j / "queue").unlink(missing_ok=True)
                save(j / "state", "cancelled")
                return dict(job=j.name, state="cancelled", worktree=str(j / "work"))
            if not active:
                return dict(job=j.name, state=st, worktree=str(j / "work"))
            cmd = {"type": "abort"}
        else:
            if not str(q.get("message", "")).strip():
                raise ValueError("Empty task")
            cmd = dict(
                type="prompt",
                message=compose_prompt(
                    q["message"], q.get("context", ""), q.get("instructions", "")
                ),
                streamingBehavior="followUp" if action == "follow_up" else "steer",
            )
        cmd["id"] = uuid.uuid4().hex[:10]
        save(j / (str(time.time_ns()) + ".cmd"), cmd)
        if active:
            return dict(
                job=j.name, request=cmd["id"], state=st, worktree=str(j / "work"), access=access
            )
        if st in ("queued", "waiting", "blocked"):
            if "priority" in q:
                try:
                    qmeta = read(j / "queue") if (j / "queue").exists() else {}
                    qmeta["priority"] = max(
                        int(qmeta.get("priority", 0) or 0),
                        int(q.get("priority") or 0),
                    )
                    save(j / "queue", qmeta)
                except (OSError, ValueError, TypeError):
                    pass
            result = dict(
                job=j.name, request=cmd["id"], state=st, worktree=str(j / "work")
            )
        else:
            has_deps = bool(meta.get("depends_on"))
            new_state = "waiting" if has_deps else "queued"
            save(
                j / "queue",
                dict(priority=int(q.get("priority") or 0), at=time.time()),
            )
            save(j / "state", new_state)
            event(
                j,
                new_state,
                "Waiting for dependency jobs"
                if has_deps
                else "Waiting for a GPU slot",
            )
            result = dict(
                job=j.name, request=cmd["id"], state=new_state, worktree=str(j / "work")
            )
    schedule()
    result["state"] = state(j)
    result["access"] = access
    return result


def job_dir(cfg, job):
    if not re.fullmatch("[0-9a-f]{12}", job):
        raise ValueError("Invalid job")
    if cfg.get("project"):
        j = ROOT / "jobs" / cfg["project"] / job
        if not (j / "meta").is_file():
            raise ValueError("Unknown job for this project")
        meta = read(j / "meta")
        if meta["project"] != cfg["project"] or (
            cfg.get("repo") and Path(meta["repo"]) != Path(cfg["repo"])
        ):
            raise ValueError("Job belongs to a different project")
        return j
    paths = list((ROOT / "jobs").glob(f"*/{job}/meta"))
    if len(paths) != 1:
        raise ValueError("Unknown or ambiguous job ID")
    return paths[0].parent


def dispatch(cfg, q):
    action = q["action"]
    if action == "list" and not cfg.get("project"):
        return [
            dict(job=p.parent.name, **read(p), state=state(p.parent))
            for p in (ROOT / "jobs").glob("*/*/meta")
        ]
    if action == "wait":
        root = ROOT / "jobs" / cfg["project"] if cfg.get("project") else ROOT / "jobs"
        if q.get("jobs") is None:
            metas = root.glob("*/meta") if cfg.get("project") else root.glob("*/*/meta")
            targets = [
                p.parent
                for p in metas
                if state(p.parent) in ACTIVE
            ]
        else:
            jobs = q["jobs"]
            if not isinstance(jobs, list) or not jobs:
                raise ValueError("jobs must be a non-empty list")
            targets = [job_dir(cfg, job) for job in jobs]
        if not targets:
            return dict(jobs=[], attention=[], timed_out=False)
        end = time.monotonic() + min(40, max(0, q.get("wait", 30)))
        while True:
            statuses = []
            for j in targets:
                meta = read(j / "meta")
                statuses.append(
                    dict(
                        job=j.name,
                        state=state(j),
                        model=meta.get("model"),
                        project=meta.get("project"),
                        repo=meta.get("repo"),
                    )
                )
            attention = [s["job"] for s in statuses if s["state"] in TERMINAL]
            timed_out = not attention and time.monotonic() >= end
            if attention or timed_out:
                return dict(jobs=statuses, attention=attention, timed_out=timed_out)
            time.sleep(0.35)
    folder = ROOT / "jobs" / cfg["project"]
    folder.mkdir(parents=True, exist_ok=True)
    if action == "list":
        return [
            dict(job=p.parent.name, **read(p), state=state(p.parent))
            for p in folder.glob("*/meta")
        ]
    if action == "start":
        probe(cfg)
        deps = q.get("depends_on") or []
        if not isinstance(deps, list):
            raise ValueError("depends_on must be a list of job IDs")
        j = folder / uuid.uuid4().hex[:12]
        j.mkdir()
        git(cfg["repo"], "worktree", "add", "--detach", str(j / "work"), q["base"])
        for dep in deps:
            if not isinstance(dep, str) or not re.fullmatch("[0-9a-f]{12}", dep):
                raise ValueError("Invalid dependency job ID")
            if not (folder / dep / "meta").is_file():
                raise ValueError("Unknown dependency job: " + dep)
        save(
            j / "meta",
            dict(
                model=q["model"],
                base=q["base"],
                project=cfg["project"],
                repo=cfg["repo"],
                depends_on=deps,
                access="yolo" if YOLO_LAUNCH else "trusted" if TRUSTED_LAUNCH else "sandbox",
            ),
        )
        q = dict(q, instructions=worktree_instructions(j / "work"))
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
                    usage=read(j / "usage.json")
                    if (j / "usage.json").exists()
                    else None,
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


def worker_options(meta, ext):
    # Queue scheduling may happen in a different process. Only the original
    # job's saved mode matters here. Jobs predating access modes stay in MXC.
    if meta.get("access") in ("trusted", "yolo"):
        tools = [] if meta["access"] == "yolo" else ["-e", str(Path(ext).with_name("trusted.ts"))]
        policy = (
            "You are a trusted worker with native read, write, edit and bash tools "
            "and network access. Work in this detached worktree for patch review. "
            f"The original checkout is {meta['repo']}. Use absolute paths to read "
            "requested ignored or uncommitted inputs there. Limit changes and "
            "downloads to the assigned task. Do not edit the original checkout "
            "unless explicitly instructed."
        )
    else:
        tools = ["--no-builtin-tools", "-e", str(ext)]
        policy = (
            "Work only inside this detached Git worktree. Use worktree-relative paths "
            "for committed files, even if the task names the original checkout. Never modify the parent "
            "checkout or install packages."
        )
    return [
        "--no-approve", *tools, "--append-system-prompt",
        policy + " Never access credentials, push or commit. Report important progress "
        "with report. If you need a decision or are blocked, call report with "
        "blocked=true and end your turn. Run relevant tests and summarize results.",
    ]


def worker(j):
    with lock(j / "live.lock"):
        proc = None
        try:
            cfg = read(ROOT / "client.json")
            meta = read(j / "meta")
            mid = meta["model"]
            git_dir = validate_worktree(j, meta)
            base_dir = Path(read(ROOT / "harness.json")["root"]).resolve(strict=True)
            node = base_dir / "node_modules/node-win-x64/bin/node.exe"
            cli = base_dir / "node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js"
            ext = base_dir / "harness/index.ts"
            if meta.get("access") == "trusted" and not all(
                (base_dir / "harness" / f).is_file()
                for f in ("trusted.ts", "trusted.mjs", "native-policy.mjs")
            ):
                raise RuntimeError("Update Pi Harness to enable native worker review.")
            if not all(p.is_file() for p in (node, cli, ext)):
                raise RuntimeError("Shared Pi Harness is incomplete, run setup.ps1")

            save(j / "state", "running")
            (j / "pid").write_text(str(os.getpid()))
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
                    PATH=str(node.parent)
                    + os.pathsep
                    + os.environ["PATH"],
                )
                if cfg.get("bash"):
                    save(j / "settings.json", dict(shellPath=cfg["bash"]))
                env["PI_HARNESS_WORKER"] = "1"
                env["PI_HARNESS_GIT"] = str(git_dir)
                env["PI_HARNESS_PROJECT"] = str(meta["repo"])
                env.pop("PI_HARNESS_NETWORK", None)
                proc = sp.Popen(
                    [
                        str(node), str(cli),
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
                        *worker_options(meta, ext),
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
            (j / "pid").unlink(missing_ok=True)
    try:
        schedule()
    except Exception:
        pass


if __name__ == "__main__":
    worker(Path(sys.argv[1]))
