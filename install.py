"""Run from the Git project root on the Windows computer with Python 3.11+."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess as sp
import time
import tomllib
import venv
from pathlib import Path


def register(conf, exe, script):
    text = conf.read_text(encoding="utf-8") if conf.exists() else ""
    existing = tomllib.loads(text).get("mcp_servers", {}).get("pi_delegate")
    if existing is not None:
        if existing.get("args") != [str(script)] or existing.get("command") != str(exe):
            raise SystemExit(
                "A different pi_delegate server already exists. Left config unchanged."
            )
        return
    new = (
        text
        + "\n[mcp_servers.pi_delegate]\ncommand = "
        + json.dumps(str(exe), ensure_ascii=False)
        + "\nargs = ["
        + json.dumps(str(script), ensure_ascii=False)
        + "]\ntool_timeout_sec = 120\n"
    )
    tomllib.loads(new)
    conf.parent.mkdir(exist_ok=True, parents=True)
    if conf.exists():
        shutil.copy2(
            conf, conf.with_name("config.pre-pi-" + str(time.time_ns()) + ".toml")
        )
    tmp = conf.with_name("pi-" + str(time.time_ns()) + ".tmp")
    tmp.write_text(new, encoding="utf-8")
    tmp.replace(conf)


def install():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--host",
        default=os.environ.get("PI_DELEGATE_HOST"),
        help="SSH alias or user@hostname",
    )
    parser.add_argument(
        "--local-client",
        action="store_true",
        help="Use client.py from this trusted checkout",
    )
    args = parser.parse_args()
    HOST = args.host or input("GPU server (user@hostname or SSH alias): ").strip()
    if not re.fullmatch(
        r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*(?:@[a-zA-Z0-9_][a-zA-Z0-9_.-]*)?", HOST
    ):
        parser.error("Use an SSH hostname, user@hostname or alias")
    repo = Path.cwd().resolve()

    def output(*cmd):
        return sp.check_output(cmd).decode().strip()

    if Path(output("git", "rev-parse", "--show-toplevel")).resolve() != repo:
        raise SystemExit("Run from your Git project root.")
    output("git", "rev-parse", "HEAD")
    folder = Path.home() / ".pi-delegate"
    folder.mkdir(exist_ok=True)
    cfg = {
        "host": HOST,
        "project": hashlib.sha256((HOST + str(repo)).encode()).hexdigest()[:24],
        "repo": str(repo),
    }
    req = dict(action="list", project=cfg["project"])
    test = sp.check_output(
        [
            "ssh",
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            HOST,
            "python3 ~/Projects/pi-delegate/server.py",
        ],
        input=json.dumps(req).encode() + b"\n",
        timeout=20,
    )
    if not isinstance(json.loads(test), list):
        raise SystemExit("Unable to connect to Pi host")
    source = Path(__file__).resolve().with_name("client.py")
    if args.local_client:
        if source != folder / "client.py":
            shutil.copyfile(source, folder / "client.py")
    else:
        sp.run(
            ["scp", "-B", HOST + ":Projects/pi-delegate/client.py", "client.py"],
            cwd=folder,
            check=True,
        )
    env = folder / "venv"
    exe = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not exe.exists():
        venv.create(env, with_pip=True)
    sp.run([str(exe), "-m", "pip", "install", "--upgrade", "mcp"], check=True)
    (folder / "client.json").write_text(json.dumps(cfg), encoding="utf-8")
    script = folder / "client.py"
    sp.run(
        [str(exe), "-c", "import client;print(client.pi_list())"],
        cwd=folder,
        check=True,
    )
    conf = Path(os.getenv("CODEX_HOME", Path.home() / ".codex")) / "config.toml"
    register(conf, exe, script)
    print("Registered pi_delegate for", repo, "in", conf)
    print("Completely restart Codex. Ask it to call pi_list first.")


if __name__ == "__main__":
    install()
