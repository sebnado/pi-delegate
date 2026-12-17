import { EventEmitter } from "node:events";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import assert from "node:assert/strict";
import install from "./notify.ts";

const root = fs.mkdtempSync(path.join(os.tmpdir(), "agent-tools-"));
process.env.PI_DELEGATE_JOBS = root;
const job = "abcdef123456",
  dir = path.join(root, "p", job);
fs.mkdirSync(dir, { recursive: true });
fs.writeFileSync(
  path.join(dir, "meta"),
  JSON.stringify({ repo: root, model: "iq4" }),
);
fs.writeFileSync(path.join(dir, "state"), JSON.stringify("done"));
const handlers = {},
  commands = {},
  tools = {},
  messages = [],
  events = new EventEmitter();
const pi = {
  on: (key, fn) => (handlers[key] = fn),
  registerTool: (t) => (tools[t.name] = t),
  registerCommand: (key, c) => (commands[key] = c),
  sendMessage: (m) => messages.push(m),
  events,
};
install(pi);
let paused = true;
events.on("harness:goal-state", (r) => (r.paused = paused));
const entry = {
  message: {
    role: "toolResult",
    toolName: "spawn_agent",
    content: [{ type: "text", text: JSON.stringify({ job, state: "queued" }) }],
  },
};
const ctx = {
  mode: "rpc",
  cwd: root,
  sessionManager: { getBranch: () => [entry] },
};
try {
  await handlers.session_start({}, ctx);
  await new Promise((r) => setImmediate(r));
  assert.equal(messages.length, 0);
  const request = {};
  events.emit("pi-delegate:pending", request);
  assert.deepEqual(request.jobs, [job]);
  let status;
  await commands.agents.handler("", {
    ui: { notify: (text) => (status = text) },
  });
  assert.ok(status.includes(job) && status.includes("done"));
  paused = false;
  events.emit("pi-delegate:release", request);
  assert.equal(request.delivered, true);
  assert.equal(messages.length, 1);
  events.emit("pi-delegate:release", request);
  assert.equal(messages.length, 1);
  for (const [name, action] of Object.entries({
    spawn_agent: "start",
    send_message: "send",
    list_agents: "list",
    agent_patch: "patch",
    inspect_agent: "inspect",
    cancel_agent: "cancel",
  })) {
    const target = "mcp__pi_delegate__pi_" + action;
    assert.deepEqual(tools[name].prepareLoadout().hiddenDeclarations, [
      target,
      "mcp__pi_delegate__pi_wait",
    ]);
    const data = { job, mode: "resume", message: "continue", task: "review" };
    let called = false;
    await tools[name].execute(
      "id",
      { ...data, project: "ignored" },
      null,
      null,
      {
        ...ctx,
        executeTool: async (t, input) => {
          called = true;
          assert.equal(t, target);
          assert.equal(input.project, root);
          if (action === "inspect") {
            assert.equal(input.cursor, -5);
            assert.equal(input.wait, 0);
          }
          return { result: { content: [] } };
        },
      },
    );
    assert.ok(called);
  }
  await assert.rejects(
    tools.spawn_agent.execute("id", {}, null, null, {
      ...ctx,
      executeTool: async () => ({
        isError: true,
        result: { content: [{ type: "text", text: "Denied" }] },
      }),
    }),
    /Denied/,
  );
  console.log(
    "Agent routing, denial, pause, result replay and session status passed.",
  );
} finally {
  await handlers.session_shutdown();
  fs.rmSync(root, { recursive: true, force: true });
}
