import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";

const JOB_ID = /^[a-f0-9]{12}$/;
const TERMINAL = new Set(["done", "failed", "cancelled", "interrupted", "needs_input", "blocked"]);
const ACTIVE = new Set(["starting", "running", "queued", "waiting"]);
const TOOL = /(?:^|__)pi_(start|inspect|wait|send|cancel)$/;

function jobsRoot(): string {
  return process.env.PI_DELEGATE_JOBS || path.join(os.homedir(), ".pi-delegate", "jobs");
}

function readJson(file: string): any {
  try {
    return JSON.parse(fs.readFileSync(file, "utf8"));
  } catch {
    return null;
  }
}

function findJob(id: string): string | null {
  let projects: string[];
  try {
    projects = fs.readdirSync(jobsRoot());
  } catch {
    return null;
  }
  for (const project of projects) {
    const dir = path.join(jobsRoot(), project, id);
    try {
      if (fs.statSync(path.join(dir, "meta")).isFile()) return dir;
    } catch {}
  }
  return null;
}

function rawState(dir: string): string {
  const value = readJson(path.join(dir, "state"));
  return typeof value === "string" ? value : "new";
}

function pidAlive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch (e: any) {
    return e && e.code === "EPERM";
  }
}

function effectiveState(dir: string): string {
  const state = rawState(dir);
  if (!ACTIVE.has(state)) return state;
  let pid = 0;
  try {
    pid = Number(fs.readFileSync(path.join(dir, "pid"), "utf8").trim());
  } catch {}
  if (pid > 0) return pidAlive(pid) ? state : "interrupted";
  if (state === "running") return "interrupted";
  try {
    const age = Date.now() - fs.statSync(path.join(dir, "state")).mtimeMs;
    if (age > 15000) return "interrupted";
  } catch {
    return "interrupted";
  }
  return state;
}

function summarize(dir: string, state: string): string {
  const picks: Record<string, string> = {};
  try {
    const lines = fs.readFileSync(path.join(dir, "events"), "utf8").trim().split("\n");
    for (const line of lines.slice(-80)) {
      try {
        const [, kind, text] = JSON.parse(line);
        if (["report", "attention", "error", "assistant"].includes(kind)) {
          picks[kind] = String(text || "").trim().replace(/\s+/g, " ");
        }
      } catch {}
    }
  } catch {}
  const text =
    state === "needs_input"
      ? picks.report || picks.attention
      : state === "failed"
        ? picks.error || picks.report || picks.assistant
        : state === "done"
          ? picks.assistant || picks.report
          : picks.report || picks.assistant || picks.error;
  const value = text || "";
  return value.length > 600 ? value.slice(0, 597) + "..." : value;
}

function formatNotices(notices: any[]): string {
  const lines = ["Pi Delegate notification:"];
  for (const n of notices) {
    const meta = n.meta || {};
    const who = [meta.model, meta.repo].filter(Boolean).join(" @ ");
    lines.push(
      `- job ${n.id}${who ? " (" + who + ")" : ""}: ${n.state}${n.detail ? " - " + n.detail : ""}`,
    );
  }
  lines.push(
    "Inspect the listed jobs with pi_inspect for details and patch review. Do not poll while workers run; wait for a notification or call pi_wait.",
  );
  return lines.join("\n");
}

function textOf(content: any): string {
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return "";
  return content
    .filter((part: any) => part && part.type === "text" && typeof part.text === "string")
    .map((part: any) => part.text)
    .join("\n")
    .trim();
}

function sessionDigest(ctx: any): string {
  let entries: any[] = [];
  try {
    entries = ctx?.sessionManager?.getEntries?.() || [];
  } catch {
    return "";
  }
  let lastUser = "";
  let lastAssistant = "";
  for (const entry of entries.slice(-60)) {
    const m = entry?.message;
    if (!m || !m.role) continue;
    if (m.role === "user") {
      const text = textOf(m.content);
      if (text) lastUser = text;
    } else if (m.role === "assistant") {
      const text = textOf(m.content);
      if (text) lastAssistant = text;
    }
  }
  const parts = [];
  if (lastUser) parts.push("User request:\n" + lastUser.slice(0, 1500));
  if (lastAssistant) parts.push("Latest assistant note:\n" + lastAssistant.slice(0, 1500));
  return parts.join("\n\n").slice(0, 3000);
}

function collectStrings(value: any, out: string[]) {
  if (typeof value === "string") out.push(value);
  else if (value && typeof value === "object") {
    for (const item of Object.values(value)) collectStrings(item, out);
  }
}

export default function (pi: any) {
  const tracked = new Set<string>();
  const notified = new Set<string>();
  const dirs = new Map<string, string>();
  let timer: any;
  let polling = false;
  let busy = false;

  function dirFor(id: string): string | null {
    if (!dirs.has(id)) {
      const found = findJob(id);
      if (!found) return null;
      dirs.set(id, found);
    }
    return dirs.get(id) || null;
  }

  function noteResult(result: any) {
    const texts: string[] = [];
    if (typeof result === "string") texts.push(result);
    else if (result && Array.isArray(result.content)) {
      for (const item of result.content) {
        if (item && typeof item.text === "string") texts.push(item.text);
      }
    }
    for (const text of texts) {
      let parsed: any;
      try {
        parsed = JSON.parse(text);
      } catch {
        continue;
      }
      const items = Array.isArray(parsed?.jobs) ? parsed.jobs : [parsed];
      for (const item of items) {
        if (!item || typeof item.job !== "string" || !JOB_ID.test(item.job)) continue;
        if (typeof item.state !== "string") continue;
        tracked.add(item.job);
        if (TERMINAL.has(item.state)) notified.add(item.job);
        else if (ACTIVE.has(item.state)) notified.delete(item.job);
      }
    }
  }

  function poll() {
    if (polling || busy) return;
    polling = true;
    try {
      const notices: any[] = [];
      for (const id of Array.from(tracked)) {
        if (notified.has(id)) continue;
        const dir = dirFor(id);
        if (!dir) continue;
        const state = effectiveState(dir);
        if (!TERMINAL.has(state)) continue;
        notified.add(id);
        notices.push({
          id,
          state,
          meta: readJson(path.join(dir, "meta")) || {},
          detail: summarize(dir, state),
        });
      }
      if (!notices.length) return;
      try {
        pi.sendMessage(
          {
            customType: "pi-delegate",
            content: formatNotices(notices),
            display: true,
            details: { jobs: notices.map((n) => ({ job: n.id, state: n.state })) },
          },
          { triggerTurn: true, deliverAs: "followUp" },
        );
      } catch {
        for (const n of notices) notified.delete(n.id);
      }
    } finally {
      polling = false;
    }
  }

  pi.on("session_start", async (_event: any, ctx: any) => {
    if (timer) clearInterval(timer);
    busy = false;
    try {
      if (ctx?.isIdle) busy = !ctx.isIdle();
    } catch {}
    tracked.clear();
    notified.clear();
    dirs.clear();
    try {
      const entries = ctx?.sessionManager?.getEntries?.() || [];
      const re = /"job"\s*:\s*"([a-f0-9]{12})"/g;
      for (const entry of entries) {
        const strings: string[] = [];
        collectStrings(entry, strings);
        for (const text of strings) {
          let match: RegExpExecArray | null;
          while ((match = re.exec(text))) {
            const id = match[1];
            const dir = dirFor(id);
            if (!dir) continue;
            tracked.add(id);
            if (!ACTIVE.has(effectiveState(dir))) notified.add(id);
          }
        }
      }
    } catch {}
    timer = setInterval(poll, 750);
  });

  pi.on("tool_call", async (event: any, ctx: any) => {
    const name = String(event?.toolName || "");
    if (!/(?:^|__)pi_start$/.test(name)) return;
    if (!event.input || typeof event.input !== "object") return;
    if (event.input.context && String(event.input.context).trim()) return;
    const digest = sessionDigest(ctx);
    if (digest) event.input.context = digest;
  });

  pi.on("tool_execution_end", async (event: any) => {
    if (!event || event.isError) return;
    const name = String(event.toolName || "");
    if (!TOOL.test(name)) return;
    try {
      noteResult(event.result);
    } catch {}
  });

  pi.on("agent_start", async () => {
    busy = true;
  });

  pi.on("agent_settled", async () => {
    busy = false;
    poll();
  });

  pi.on("session_shutdown", async () => {
    if (timer) clearInterval(timer);
    timer = undefined;
  });
}
