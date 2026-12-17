"""Install the native client, a private Pi runtime and MCP tools for Codex, Pi and Claude Code."""

import argparse
import base64
import getpass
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
PI_PACKAGE = "@earendil-works/pi-coding-agent"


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


def register_clients(exe, clients):
    script = DEST / "client.py"
    home = Path.home()
    claude = shutil.which("claude")
    if clients is None:
        clients = ["codex"]
        if shutil.which("pi"):
            clients.append("pi")
        if claude:
            clients.append("claude")
    failures = []
    for name in dict.fromkeys(clients):
        try:
            register_one(name, exe, script, home, claude)
        except (SystemExit, OSError, ValueError, sp.SubprocessError) as exc:
            failures.append(f"{name}: {exc}")
    if failures:
        raise SystemExit("Registration failed for the following clients:\n" + "\n".join(failures))
    print("Restart selected clients completely, then ask each to call pi_health.")


def register_one(name, exe, script, home, claude):
    if name == "claude" and not claude:
        raise SystemExit("Install Claude Code and reopen the terminal, or omit claude.")
    if name == "codex":
        conf = Path(os.getenv("CODEX_HOME", home / ".codex")) / "config.toml"
        register(conf, exe, script)
    else:
        if name == "pi":
            root = Path(os.getenv("PI_CODING_AGENT_DIR", home / ".pi/agent"))
            conf = root / "mcp.json"
            cli = DEST / "runtime/node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js"
            command = [shutil.which("node") or "node", str(cli), "mcp", "add",
                       "pi_delegate", "--exposure", "direct"]
        else:
            root = Path(os.getenv("CLAUDE_CONFIG_DIR", home / ".claude"))
            conf = (root if "CLAUDE_CONFIG_DIR" in os.environ else home) / ".claude.json"
            command = [claude, "mcp", "add", "--scope", "user", "pi_delegate"]
        data = json.loads(conf.read_text(encoding="utf-8-sig")) if conf.exists() else {}
        entry = data.get("mcpServers", {}).get("pi_delegate")
        skill = root / "skills/pi-delegate/SKILL.md"
        body = (SOURCE / "skills/pi-delegate/SKILL.md").read_bytes()
        if skill.exists() and skill.read_bytes() != body:
            raise SystemExit(f"Existing skill differs at {skill}. Back it up and move it first.")
        if entry is None:
            sp.run([*command, "--", str(exe), str(script)], cwd=DEST, check=True, timeout=60)
            if name == "pi":
                saved = json.loads(conf.read_text(encoding="utf-8-sig")) if conf.exists() else {}
                entry = saved.get("mcpServers", {}).get("pi_delegate")
                if not entry:
                    raise SystemExit(f"Pi did not save pi_delegate in {conf}. Check PI_CODING_AGENT_DIR.")
        if entry is not None and (entry.get("command") != str(exe) or entry.get("args") != [str(script)]):
            raise SystemExit(f"Different pi_delegate entry in {conf}. Left it unchanged.")
        skill.parent.mkdir(parents=True, exist_ok=True)
        if not skill.exists():
            skill.write_bytes(body)
        if name == "pi":
            ext_dir = root / "extensions"
            ext = ext_dir / "pi-delegate-notify.ts"
            ext_body = (SOURCE / "notify.ts").read_bytes()
            if ext.exists() and ext.read_bytes() != ext_body:
                raise SystemExit(
                    f"Existing extension differs at {ext}. Back it up and move it first."
                )
            ext_dir.mkdir(parents=True, exist_ok=True)
            if not ext.exists():
                ext.write_bytes(ext_body)
    print(f"Registered pi_delegate globally for {name} in {conf}")



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--project", help=argparse.SUPPRESS
    )  # legacy option, never pins a checkout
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
        help="Check the installed MCP client and each saved route",
    )
    parser.add_argument(
        "--clients", nargs="+", choices=["codex", "pi", "claude"],
        help="Register selected clients (default Codex plus detected Pi and Claude Code)",
    )
    parser.add_argument(
        "--register-only", action="store_true",
        help="Attach clients to an existing native installation without downloading or pairing",
    )
    args = parser.parse_args()
    if args.register_only and (args.check or args.pair or args.endpoint):
        parser.error("--register-only cannot be combined with --check, --pair or --endpoint")
    os.umask(0o077)
    config = DEST / "client.json"
    old = json.loads(config.read_text(encoding="utf-8-sig")) if config.exists() else {}
    env = DEST / "venv"
    exe = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if args.register_only:
        if old.get("mode") != "local" or not exe.exists() or not (DEST / "client.py").is_file():
            raise SystemExit("Run setup first")
        register_clients(exe, args.clients)
        return
    if args.check:
        if old.get("mode") != "local":
            raise SystemExit("Run setup first")
        if not (DEST / "test_responsive.py").is_file():
            raise SystemExit(
                "Run setup_local.py again to update the installed MCP client"
            )
        print("Worker Pi", run(old["node"], old["pi"], "--version"), flush=True)
        print("Checking installed MCP client during a pending job...", flush=True)
        sp.run(
            [str(exe), "-m", "unittest", "test_responsive", "-v"],
            cwd=DEST,
            check=True,
            timeout=30,
        )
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
    if args.project:
        print(
            "--project is no longer needed. Pi Delegate works across local Git projects."
        )
    if not shutil.which("git"):
        raise SystemExit("Install Git and reopen your terminal")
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
        cfg = {k: old[k] for k in ("token", "pin", "endpoints")}
    if args.endpoint:
        cfg["endpoints"] = args.endpoint
    print("GPU connection:", validate(cfg))
    DEST.mkdir(mode=0o700, exist_ok=True, parents=True)
    if not exe.exists():
        venv.create(env, with_pip=True)
    sp.run(
        [
            str(exe),
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--upgrade",
            "mcp",
            "filelock",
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
            "--ignore-scripts",
            "--save-exact=false",
            PI_PACKAGE + "@latest",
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
        "notify.ts",
        "test_responsive.py",
    ]:
        shutil.copyfile(SOURCE / name, DEST / name)
    cfg.update(
        mode="local",
        node=node,
        pi=str(pi),
        bash=bash,
    )
    # Older sessions stored the repository only in client.json.
    if old.get("mode") == "local" and old.get("repo") and old.get("project"):
        for path in (DEST / "jobs" / old["project"]).glob("*/meta"):
            meta = json.loads(path.read_text(encoding="utf-8"))
            if "repo" not in meta:
                pending = path.with_suffix(".upgrade")
                pending.write_text(
                    json.dumps(dict(meta, repo=old["repo"])), encoding="utf-8"
                )
                pending.replace(path)
    tmp = DEST / "client.tmp"
    tmp.write_text(json.dumps(cfg), encoding="utf-8")
    tmp.replace(config)
    sp.run(
        [
            str(exe),
            "-c",
            'import client,local_agent; print(client.pi_list()["mode"])',
        ],
        cwd=DEST,
        check=True,
    )
    register_clients(exe, args.clients)


if __name__ == "__main__":
    main()
