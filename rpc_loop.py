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
                if m.get("stopReason") in ("error", "length", "aborted"):
                    failed = True
                    event(j, "error", m.get("errorMessage") or m["stopReason"])
        if t == "extension_ui_request":
            raise RuntimeError("Pi requested interactive UI")
