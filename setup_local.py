"""Install the native client, a private Pi runtime and Codex MCP registration."""

import argparse
import base64
import getpass
import hashlib
import json
import os
import shutil
import subprocess as sp
import venv
from pathlib import Path

from install import register
from transport import probe

SOURCE = Path(__file__).resolve().parent
DEST = Path.home() / ".pi-delegate"
PI_VERSION = "1.5.0"


def run(*args):
    return sp.check_output(args, encoding="utf-8").strip()


def validate(cfg):
    if (
        not cfg.get("endpoints")
        or len(cfg.get("pin", "")) != 64
        or len(cfg.get("token", "")) < 32
    ):
        raise ValueError("Invalid setup code")
    return probe(cfg)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path.cwd())
    parser.add_argument(
        "--endpoint",
        action="append",
        help="Override route order with repeated https://host:port",
    )
    parser.add_argument(
        "--pair", action="store_true", help="Replace a saved server connection"
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check each saved route without changing settings",
    )
    args = parser.parse_args()
    os.umask(0o077)
    config = DEST / "client.json"
    old = json.loads(config.read_text(encoding="utf-8-sig")) if config.exists() else {}
    if args.check:
        if old.get("mode") != "local":
            raise SystemExit("Run setup first")
        ok = False
        for ep in old["endpoints"]:
            try:
                print(validate(dict(old, endpoints=[ep])))
                ok = True
            except Exception as exc:
                print(ep, str(exc))
        if not ok:
            raise SystemExit(1)
        return
    repo = args.project.resolve()
    if (
        Path(run("git", "-C", str(repo), "rev-parse", "--show-toplevel")).resolve()
        != repo
    ):
        raise SystemExit("Choose a Git root")
    run("git", "-C", str(repo), "rev-parse", "HEAD")
    if repo == DEST or repo in DEST.parents:
        raise SystemExit("Choose a project outside the client install directory")
    node = shutil.which("node")
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if (
        not node
        or not npm
        or tuple(map(int, run(node, "-p", "process.versions.node").split(".")[:2]))
        < (22, 19)
    ):
        raise SystemExit("Install Node.js 24 LTS with npm and reopen the terminal")
    bash = None
    if os.name == "nt":
        roots = [
            Path(shutil.which("git")).resolve().parent.parent,
            Path(os.getenv("ProgramFiles", "C:/Program Files")) / "Git",
        ]
        bash = next(
            (str(d / "bin/bash.exe") for d in roots if (d / "bin/bash.exe").exists()),
            None,
        )
        if not bash:
            raise SystemExit("Install Git for Windows including Git Bash")
    if old.get("mode") != "local" or args.pair:
        try:
            code = getpass.getpass("Private Pi setup code (hidden): ").strip()
            data = json.loads(base64.urlsafe_b64decode(code))
            cfg = {k: data[k] for k in ["token", "pin", "endpoints"]}
        except Exception:
            raise SystemExit(
                "Invalid code. Copy only the private setup code."
            ) from None
    else:
        cfg = old
    if args.endpoint:
        cfg["endpoints"] = args.endpoint
    print("GPU connection:", validate(cfg))
    DEST.mkdir(mode=0o700, exist_ok=True, parents=True)
    env = DEST / "venv"
    exe = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not exe.exists():
        venv.create(env, with_pip=True)
    sp.run(
        [
            str(exe),
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "mcp==1.30.0",
            "filelock>=3.17,<4",
        ],
        check=True,
    )
    runtime = DEST / "runtime"
    runtime.mkdir(exist_ok=True)
    sp.run(
        [
            npm,
            "install",
            "--no-audit",
            "--no-fund",
            "--save-exact",
            "@earendil-works/pi-coding-agent@" + PI_VERSION,
        ],
        cwd=runtime,
        check=True,
    )
    pi = runtime / "node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js"
    print("Pi", run(node, str(pi), "--version"))
    for name in [
        "client.py",
        "local_agent.py",
        "rpc_loop.py",
        "transport.py",
        "report.ts",
    ]:
        shutil.copyfile(SOURCE / name, DEST / name)
    cfg.update(
        mode="local",
        node=node,
        pi=str(pi),
        bash=bash,
        repo=str(repo),
        project=hashlib.sha256(str(repo).encode()).hexdigest()[:24],
    )
    tmp = DEST / "client.tmp"
    tmp.write_text(json.dumps(cfg), encoding="utf-8")
    tmp.replace(config)
    sp.run(
        [
            str(exe),
            "-c",
            'import client,local_agent; print(client.pi_list()["project"])',
        ],
        cwd=DEST,
        check=True,
    )
    conf = Path(os.getenv("CODEX_HOME", Path.home() / ".codex")) / "config.toml"
    register(conf, exe, DEST / "client.py")
    print("Registered pi_delegate in", conf, "for", repo)
    print("Restart Codex completely, then ask it to call pi_list.")


if __name__ == "__main__":
    main()
