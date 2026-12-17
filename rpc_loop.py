import json
import queue
import threading


def pump(j, proc, mid, lock, read, save, event):
    events = queue.Queue()

    def reader():
        for line in proc.stdout:
            events.put(line)
        events.put(None)

    threading.Thread(target=reader, daemon=True).start()
    event(j, "model", mid)
    usage_file = j / "usage.json"
    try:
        usage = read(usage_file) if usage_file.exists() else {}
        if not isinstance(usage, dict):
            usage = {}
    except Exception:
        usage = {}
    pending = set()
    done = False
    abort = False
    failed = False
    blocked = False
    while True:
        with lock(j / "send.lock"):
            for p in sorted(j.glob("*.cmd")):
                cmd = read(p)
                pending.add(cmd["id"])
                done = False
                if cmd["type"] == "abort":
                    abort = True
                else:
                    blocked = False
                proc.stdin.write(json.dumps(cmd) + "\n")
                proc.stdin.flush()
                p.unlink()
                event(j, "sent", cmd["id"] + " " + cmd.get("message", "abort"))
            if done and not pending and events.empty():
                outcome = (
                    "cancelled"
                    if abort
                    else "failed"
                    if failed
                    else "needs_input"
                    if blocked
                    else "done"
                )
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
                args = e.get("args") or {}
                message = str(args.get("message", ""))
                if args.get("blocked"):
                    blocked = True
                    event(j, "attention", "needs_input: " + message)
                event(j, "report", message)
            else:
                event(
                    j,
                    e.get("toolName", "tool"),
                    str(
                        e.get("args", {}).get("command")
                        or e.get("args", {}).get("path", "")
                    )[:600],
                )
        if t == "tool_execution_end":
            event(
                j,
                "result",
                str((e.get("result", {}).get("content") or [{}])[0].get("text", ""))[
                    -900:
                ],
            )
        if t == "message_end":
            m = e["message"]
            if m["role"] == "assistant":
                for c in m.get("content", []):
                    if c.get("type") == "text":
                        event(j, "assistant", c["text"])
                u = m.get("usage") or {}
                if u:
                    usage["requests"] = int(usage.get("requests", 0) or 0) + 1
                    for key in (
                        "input",
                        "output",
                        "cacheRead",
                        "cacheWrite",
                        "reasoning",
                        "totalTokens",
                    ):
                        usage[key] = int(usage.get(key, 0) or 0) + int(
                            u.get(key, 0) or 0
                        )
                    usage["durationMs"] = float(
                        usage.get("durationMs", 0) or 0
                    ) + float(m.get("durationMs") or 0)
                    seconds = usage["durationMs"] / 1000
                    usage["outputTps"] = (
                        round(usage.get("output", 0) / seconds, 1) if seconds > 0 else 0
                    )
                    save(usage_file, usage)
                if m.get("stopReason") in ("error", "length", "aborted"):
                    failed = True
                    event(j, "error", m.get("errorMessage") or m["stopReason"])
        if t == "extension_ui_request":
            message = str(e.get("message", ""))
            if e.get("method") == "notify" and message.startswith("PI_HARNESS_REVIEW "):
                event(j, "attention", "needs_input: " + message[:250])
                event(j, "report", "Worker stopped before execution. Review in parent: " + message[18:250])
                # The model may keep calling tools and never emit agent_end.
                # The supervisor can resume from the saved session in a new worker.
                with lock(j / "send.lock"):
                    save(j / "state", "cancelled" if abort else "needs_input")
                return
            raise RuntimeError("Pi requested interactive UI")
