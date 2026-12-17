"""Install the native client, the shared Pi harness connection and MCP tools for Codex, Pi and Claude Code."""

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


def shared_runtime(explicit=None):
    """Resolve the same installation used by the Windows and Git Bash launchers."""
    marker = DEST / "harness.json"
    if explicit:
        root = Path(explicit)
    elif (SOURCE.parent / "harness/launch.mjs").is_file():
        root = SOURCE.parent
    elif marker.is_file():
        root = Path(json.loads(marker.read_text(encoding="utf-8-sig"))["root"])
    else:
        launcher = shutil.which("pi.cmd")
        if not launcher:
            raise SystemExit("Install Pi Harness first or specify --harness PATH")
        root = Path(launcher).parent
    root = root.resolve()
    node = root / "node_modules/node-win-x64/bin/node.exe"
    cli = root / "node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js"
    if not all(p.is_file() for p in (node, cli, root / "harness/index.ts", root / "harness/launch.mjs")):
        raise SystemExit(f"Incomplete shared Pi Harness at {root}. Run its setup.ps1 first.")
    return root, str(node), str(cli)


def link_runtime(config, cfg, runtime):
    root, node, cli = runtime
    cfg.update(node=node, pi=cli)
    for target, obj in [(DEST / "harness.json", {"root": str(root)}), (config, cfg)]:
        tmp = target.with_suffix(".new")
        tmp.write_text(json.dumps(obj), encoding="utf-8")
        tmp.replace(target)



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


def check_managed_file(target, body, old_hash):
    """Upgrade an unmodified released version, preserving locally edited files."""
    if not target.exists():
        return
    current = target.read_bytes().replace(b"\r\n", b"\n")
    if current == body.replace(b"\r\n", b"\n"):
        return
    if hashlib.sha256(current).hexdigest() not in old_hash.split():
        raise SystemExit(f"Existing file differs at {target}. Back it up and move it first.")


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
            _, shared_node, cli = shared_runtime()
            command = [shared_node, cli, "mcp", "add",
                       "pi_delegate", "--exposure", "direct"]
        else:
            root = Path(os.getenv("CLAUDE_CONFIG_DIR", home / ".claude"))
            conf = (root if "CLAUDE_CONFIG_DIR" in os.environ else home) / ".claude.json"
            command = [claude, "mcp", "add", "--scope", "user", "pi_delegate"]
        data = json.loads(conf.read_text(encoding="utf-8-sig")) if conf.exists() else {}
        entry = data.get("mcpServers", {}).get("pi_delegate")
        skill = root / "skills/pi-delegate/SKILL.md"
        body = (SOURCE / "skills/pi-delegate/SKILL.md").read_bytes()
        check_managed_file(skill, body, "b74d95069388c3cae9616892a27dfa16e79186dc720d7924cf844af680d39560 a6c6fafde0ef239fb8e8c6fddd783f895c72382b966e83e2fc40f0f7ca862850 3b39eac9b213b352bb625e01349c6fe7e4cc39f3efd89f58ffcda24dcc007fa1 194829881855cea48b8a368393a92a229894c0f174809a248aeb32326285d016")
        if name == "pi":
            ext = root / "extensions/pi-delegate-notify.ts"
            ext_body = (SOURCE / "notify.ts").read_bytes()
            check_managed_file(ext, ext_body, "196ae1a67aa6369c5b968e5c26c1c55205b4f36b918c90b55b7dd6d03ad32db7 5e053118e6c5cb3179d3b43e416fefb94d3e15fffca25b662e69d89c43892f78 17fec9ad0a60f73d52636778133000286ea18d372c0e78d7e1fa57536c524c0b")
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
        if not skill.exists() or skill.read_bytes() != body:
            skill.write_bytes(body)
        if name == "pi":
            ext.parent.mkdir(parents=True, exist_ok=True)
            if not ext.exists() or ext.read_bytes() != ext_body:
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
    parser.add_argument("--harness", help="Root of the single Windows Pi Harness installation")
    parser.add_argument("--link-only", action="store_true", help="Relink an installed native bridge without downloading packages")
    args = parser.parse_args()
    if args.register_only and (args.check or args.pair or args.endpoint):
        parser.error("--register-only cannot be combined with --check, --pair or --endpoint")
    os.umask(0o077)
    config = DEST / "client.json"
    old = json.loads(config.read_text(encoding="utf-8-sig")) if config.exists() else {}
    env = DEST / "venv"
    exe = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    runtime = shared_runtime(args.harness)
    if args.link_only:
        if old.get("mode") != "local" or not exe.is_file():
            raise SystemExit("Run setup first")
        shutil.copyfile(SOURCE / "local_agent.py", DEST / "local_agent.py")
        link_runtime(config, old, runtime)
        print("Worker Pi linked to", runtime[0])
        return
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
        if (old.get("node"), old.get("pi")) != runtime[1:]:
            raise SystemExit("Run setup_local.py --link-only to update the shared runtime paths")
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
    _, node, pi = runtime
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
    link_runtime(config, cfg, runtime)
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
