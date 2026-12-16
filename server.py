#!/usr/bin/env python3
import fcntl
import json
import os
import pathlib
import queue
import re
import shutil
import subprocess as sp
import sys
import tarfile
import threading
import time
import urllib.request as url
import uuid

P = pathlib.Path
ROOT = P(__file__).resolve().parent
HOME = P.home()
BASE = HOME / ".local/state/pi-delegate"
os.umask(0o077)
BASE.mkdir(exist_ok=True, parents=True)
os.environ["PATH"] = (
    str(HOME / ".local/bin")
    + ":"
    + str(HOME / ".nvm/versions/node/v24.19.0/bin")
    + ":/usr/local/bin:/usr/bin:/bin"
)
DEFAULT = "ghcr.io/open-webui/open-webui:v0.13.0-slim"


def run(*args, **kw):
    return sp.check_output(args, stderr=sp.PIPE, **kw)


def save(p, obj):
    t = p.with_suffix(".tmp" + uuid.uuid4().hex)
    t.write_text(json.dumps(obj))
    t.replace(p)


def read(p):
    return json.loads(p.read_text())


def event(j, kind, text):
    with (j / "events").open("a") as f:
        f.write(json.dumps([int(time.time()), kind, str(text)[:6000]]) + "\n")


def lock(p):
    f = p.open("a")
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


def git(j, *args):
    return run(
        "git",
        "--git-dir=" + str(j / "git"),
        "--work-tree=" + str(j / "work"),
        *args,
        cwd=j / "work",
        env=dict(
            PATH=os.environ["PATH"], HOME=str(j), GIT_CONFIG_NOSYSTEM="1", LC_ALL="C"
        ),
    )


def create(q):
    j = BASE / uuid.uuid4().hex[:12]
    j.mkdir()
    w = j / "work"
    w.mkdir()
    total = 0
    with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as arc:
        for f in arc:
            p = P(f.name)
            if (
                p.is_absolute()
                or ".." in p.parts
                or ".git" in p.parts
                or f.issym()
                or f.islnk()
            ):
                raise ValueError("Unsupported archive path or symlink")
            if f.isdir():
                continue
            total += f.size
            if not f.isfile() or total > 256 * 1024**2:
                raise ValueError("Unsupported archive or >256 MiB")
            dst = w / p
            dst.parent.mkdir(parents=True, exist_ok=True)
            with dst.open("xb") as out:
                shutil.copyfileobj(arc.extractfile(f), out)
            dst.chmod(0o755 if f.mode & 0o111 else 0o644)
    git(j, "init", "-q")
    (j / "git/info/exclude").write_text("__pycache__/\n*.pyc\n.pytest_cache/\n")
    git(j, "add", "-f", ".")
    git(
        j,
        "-c",
        "user.name=Pi",
        "-c",
        "user.email=pi@localhost",
        "commit",
        "--allow-empty",
        "-qm",
        "snapshot",
    )
    save(j / "meta", dict(model=q["model"], base=q["base"], project=q["project"]))
    return j


def state(j):
    s = read(j / "state") if (j / "state").exists() else "new"
    if s in ("starting", "running") and sp.call(
        [
            "tmux",
            "has-session",
            "-t",
            "=pi-" + j.name + "-" + (j / "generation").read_text(),
        ],
        stdout=sp.DEVNULL,
        stderr=sp.DEVNULL,
    ):
        return "interrupted"
    return s


def inspect(j, cursor=0):
    lines = (j / "events").read_text().splitlines() if (j / "events").exists() else []
    i = max(0, cursor if cursor >= 0 else len(lines) + cursor)
    part = lines[i : i + 12]
    return dict(
        job=j.name,
        **read(j / "meta"),
        state=state(j),
        cursor=i + len(part),
        total=len(lines),
        events=[json.loads(x) for x in part],
    )


def send(j, q):
    with lock(j / "send.lock"):
        active = state(j) in ("starting", "running")
        action = q["action"]
        if action == "cancel" and not active:
            return inspect(j, -3)
        if action != "cancel" and not q.get("message", "").strip():
            raise ValueError("Empty message")
        cmd = (
            {"type": "abort"}
            if action == "cancel"
            else {
                "type": "prompt",
                "message": q["message"],
                "streamingBehavior": "followUp" if action == "follow_up" else "steer",
            }
        )
        cmd["id"] = uuid.uuid4().hex[:10]
        save(j / (str(time.time_ns()) + ".cmd"), cmd)
        if not active:
            generation = uuid.uuid4().hex[:5]
            (j / "generation").write_text(generation)
            save(j / "state", "starting")
            run(
                "tmux",
                "new-session",
                "-d",
                "-s",
                "pi-" + j.name + "-" + generation,
                "-c",
                str(j),
                sys.executable,
                str(ROOT / "server.py"),
                "worker",
                j.name,
            )
        return dict(job=j.name, request=cmd["id"], state=state(j))


def health(port):
    try:
        return json.load(url.urlopen("http://127.0.0.1:%s/health" % port, timeout=3))
    except Exception:
        return {}


def choose(j):
    model = read(j / "meta")["model"]
    port = 8080 if model == "flash" else 8081
    mid = {
        "flash": "qwen3.8-flash-next-unsloth-ud-q4_k_xl",
        "iq4": "qwen4-35b-a3b-ud-iq4_xs",
        "q5": "qwen4-35b-a3b-ud-q5_k_xl",
    }[model]
    with lock(BASE / "gpu.lock"):
        h = health(port)
        if h.get("model") != mid or h.get("max_context") != 262144:
            for k in BASE.glob("*/state"):
                if k.parent != j and state(k.parent) == "running":
                    raise ValueError(
                        "Another worker owns the GPU. Resume after it finishes."
                    )
            for p in [8080, 8081]:
                if run(
                    "ss", "-Htn", "state", "established", "sport", "=", ":" + str(p)
                ).strip():
                    raise ValueError("GPU endpoint busy; resume later")
            flash = ["strata", "launch", "--preset", "flash-q4-lan", "--yes"]
            if port == 8080:
                if health(8080):
                    raise ValueError("Port 8080 occupied")
                if health(8081):
                    run("qwen4", "stop")
                try:
                    run(*flash, "--no-tui", timeout=300)
                except Exception:
                    if not health(8080):
                        run("qwen4", "start", timeout=300)
                    raise
            else:
                if health(8080).get("model", "").startswith("qwen3.8-flash-next"):
                    run(*flash, "--stop")
                run("qwen4", "use", model, timeout=300)
            h = health(port)
        if h.get("model") != mid or h.get("max_context") != 262144:
            raise ValueError("Requested 256K profile unavailable")
        save(j / "state", "running")
    key = (
        read(HOME / ".config/strata/launch-presets/flash-q4-lan.json")["api_key"]
        if port == 8080
        else (HOME / ".local/share/local-llm/qwen4/key").read_text().strip()
    )
    provider = read(HOME / ".pi/agent/models.json")["providers"][
        "strata" if port == 8080 else "strata4"
    ]
    provider.update(apiKey="$DELEGATE_KEY", baseUrl=f"http://127.0.0.1:{port}/v1")
    provider["models"][0].update(id=mid, contextWindow=262144, maxTokens=32768)
    save(j / "models.json", {"providers": {"localworker": provider}})
    return mid, key


def worker(j):
    os.chdir(j)
    proc = None
    outcome = "failed"
    try:
        mid, key = choose(j)
        image = (
            (ROOT / "image").read_text().strip()
            if (ROOT / "image").exists()
            else DEFAULT
        )
        env = dict(
            PATH=os.environ["PATH"],
            HOME=str(HOME),
            PI_CODING_AGENT_DIR=str(j),
            DELEGATE_KEY=key,
            DELEGATE_ID=j.name,
            DELEGATE_IMAGE=image,
            DELEGATE_BOX=str(ROOT / "box"),
        )
        proc = sp.Popen(
            [
                "pi",
                "--offline",
                "--mode",
                "rpc",
                "--session",
                str(j / "session.jsonl"),
                "--no-mcp",
                "--no-builtin-tools",
                "--no-extensions",
                "--no-skills",
                "--no-context-files",
                "-e",
                str(ROOT / "shell.ts"),
                "--model",
                "localworker/" + mid,
                "--thinking",
                "high",
                "--system-prompt",
                "You are a coding subagent. Use bash to inspect and modify the isolated project /work with quoted heredocs. No network or Git. Use report for important progress, questions or blockers. Run relevant tests, then summarize changes. Never claim tests you did not run.",
            ],
            env=env,
            stdin=sp.PIPE,
            stdout=sp.PIPE,
            stderr=(j / "stderr").open("a"),
            text=True,
        )
        events = queue.Queue()

        def reader():
            for line in proc.stdout:
                events.put(line)
            events.put(None)

        threading.Thread(target=reader, daemon=True).start()
        event(j, "model", mid)
        pending = set()
        done = False
        abort = False
        failed = False
        while True:
            with lock(j / "send.lock"):
                for p in sorted(j.glob("*.cmd")):
                    cmd = read(p)
                    pending.add(cmd["id"])
                    done = False
                    if cmd["type"] == "abort":
                        abort = True
                    proc.stdin.write(json.dumps(cmd) + "\n")
                    proc.stdin.flush()
                    p.unlink()
                    event(j, "sent", cmd["id"] + " " + cmd.get("message", "abort"))
                if done and not pending and events.empty():
                    outcome = "cancelled" if abort else "failed" if failed else "done"
                    save(j / "state", outcome)
                    break
            try:
                line = events.get(timeout=0.2)
            except queue.Empty:
                continue
            if line is None:
                raise RuntimeError("Pi exited unexpectedly")
            e = json.loads(line)
            t = e.get("type")
            if t == "response":
                pending.discard(e.get("id"))
                if not e.get("success"):
                    raise RuntimeError(str(e.get("error")))
                event(j, "accepted", e.get("id"))
            if t == "agent_start":
                done = False
            if t == "agent_end":
                done = True
            if t == "tool_execution_start":
                if e.get("toolName") == "report":
                    event(j, "report", e.get("args", {}).get("message", ""))
                else:
                    event(j, "shell", e.get("args", {}).get("command", "")[:600])
            if t == "tool_execution_end":
                event(
                    j,
                    "result",
                    str(e.get("result", {}).get("content", [{}])[0].get("text", ""))[
                        -900:
                    ],
                )
            if t == "message_end":
                m = e["message"]
                if m["role"] == "assistant":
                    for c in m.get("content", []):
                        if c.get("type") == "text":
                            event(j, "assistant", c["text"])
                    if m.get("stopReason") in ("error", "length", "aborted"):
                        failed = True
                        event(j, "error", m.get("errorMessage") or m["stopReason"])
            if t == "extension_ui_request":
                raise RuntimeError("Pi requested interactive UI")
    except Exception as exc:
        event(j, "error", str(exc)[:500])
        save(j / "state", "failed")
    finally:
        if proc:
            proc.stdin.close()
            try:
                proc.wait(4)
            except sp.TimeoutExpired:
                proc.terminate()


def main():
    q = json.loads(sys.stdin.buffer.readline())
    action = q["action"]
    if action == "list":
        return [
            dict(job=p.parent.name, **read(p), state=state(p.parent))
            for p in BASE.glob("*/meta")
            if read(p)["project"] == q["project"]
        ]
    if action == "start":
        j = create(q)
    else:
        if not re.fullmatch("[a-f0-9]{12}", q["job"]):
            raise ValueError("Invalid job")
        j = BASE / q["job"]
        if read(j / "meta")["project"] != q["project"]:
            raise ValueError("Wrong project")
    if action == "inspect":
        end = time.monotonic() + min(40, q.get("wait", 0))
        while True:
            data = inspect(j, q.get("cursor", 0))
            if (
                data["events"]
                or data["state"] not in ("running", "starting")
                or time.monotonic() >= end
            ):
                return data
            time.sleep(0.4)
    if action == "patch":
        if state(j) in ("running", "starting"):
            raise ValueError("Wait for completion before exporting")
        with lock(j / "index.lock"):
            git(j, "add", "-A", ".")
            patch = git(j, "diff", "--cached", "--binary", "HEAD")
            if len(patch) > 16 * 1024**2:
                raise ValueError("Patch over 16 MiB")
            import base64

            return dict(
                base=read(j / "meta")["base"], patch=base64.b64encode(patch).decode()
            )
    if action in ("start", "steer", "follow_up", "cancel", "resume"):
        return send(j, q)
    raise ValueError("Unknown action")


if __name__ == "__main__":
    if sys.argv[1:2] == ["worker"]:
        worker(BASE / sys.argv[2])
    else:
        try:
            print(json.dumps(main()))
        except Exception as exc:
            print(json.dumps(dict(error=str(exc)[:500])))
