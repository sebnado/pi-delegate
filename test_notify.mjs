import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "pi-notify-"));
const jobs = path.join(tmp, "jobs");
process.env.PI_DELEGATE_JOBS = jobs;

const id = "abcdef123456";
const dir = path.join(jobs, "test", id);
fs.mkdirSync(dir, { recursive: true });
fs.writeFileSync(path.join(dir, "meta"), JSON.stringify({ model: "q5", repo: tmp, project: "test" }));
fs.writeFileSync(path.join(dir, "state"), JSON.stringify("running"));
fs.writeFileSync(path.join(dir, "pid"), String(process.pid));
fs.writeFileSync(
  path.join(dir, "events"),
  JSON.stringify([0, "report", "Need a decision about the API"]) + "\n",
);

const handlers = {};
const sent = [];
const available=["pi_start","pi_wait","pi_inspect","pi_list","pi_patch","read"];
let active=[...available];
const pi = {
  getActiveTools:()=>active,
  setActiveTools:names=>{active=names},
  on(name, fn) {
    handlers[name] = fn;
  },
  sendMessage(message, options) {
    sent.push({ message, options });
  },
};

const { default: factory } = await import("./notify.ts");
factory(pi);

// Auto-capture parent context for pi_start when the model omitted it.
const captured = {};
await handlers.tool_call(
  { toolName: "mcp__pi_delegate__pi_start", input: captured },
  {
    sessionManager: {
      getEntries: () => [
        { message: { role: "user", content: [{ type: "text", text: "Fix the parser bug" }] } },
        { message: { role: "assistant", content: [{ type: "text", text: "I will inspect parser.ts" }] } },
      ],
    },
  },
);
assert.match(captured.context, /Fix the parser bug/);
assert.match(captured.context, /inspect parser\.ts/);
const explicit = { context: "explicit context" };
await handlers.tool_call(
  { toolName: "mcp__pi_delegate__pi_start", input: explicit },
  { sessionManager: { getEntries: () => [] } },
);
assert.equal(explicit.context, "explicit context");

await handlers.session_start({}, { sessionManager: { getEntries: () => [] } });
await handlers.tool_execution_end({
  toolName: "mcp__pi_delegate__pi_start",
  result: { content: [{ type: "text", text: JSON.stringify({ job: id, state: "starting" }) }] },
});

fs.writeFileSync(path.join(dir, "state"), JSON.stringify("needs_input"));
await new Promise((r) => setTimeout(r, 1300));
assert.equal(sent.length, 1, "expected one notification");
assert.equal(sent[0].options.triggerTurn, true);
assert.equal(sent[0].options.deliverAs, "followUp");
assert.match(sent[0].message.content, new RegExp(id));
assert.match(sent[0].message.content, /needs_input/);
assert.match(sent[0].message.content, /Need a decision/);

await new Promise((r) => setTimeout(r, 900));
assert.equal(sent.length, 1, "notification must not repeat");

const doneId = "abcdef654321";
const doneDir = path.join(jobs, "test", doneId);
fs.mkdirSync(doneDir, { recursive: true });
fs.writeFileSync(path.join(doneDir, "meta"), JSON.stringify({ model: "q5", repo: tmp, project: "test" }));
fs.writeFileSync(path.join(doneDir, "state"), JSON.stringify("done"));
fs.writeFileSync(path.join(doneDir, "events"), JSON.stringify([0, "assistant", "All good"]) + "\n");
await handlers.tool_execution_end({
  toolName: "mcp__pi_delegate__pi_inspect",
  result: { content: [{ type: "text", text: JSON.stringify({ job: doneId, state: "done" }) }] },
});
await new Promise((r) => setTimeout(r, 900));
assert.equal(sent.length, 1, "inspected terminal job must not notify");

// Resuming a session with an active job in history must watch it and notify.
const resumedId = "abcdef777777";
const resumedDir = path.join(jobs, "test", resumedId);
fs.mkdirSync(resumedDir, { recursive: true });
fs.writeFileSync(path.join(resumedDir, "meta"), JSON.stringify({ model: "q5", repo: tmp, project: "test" }));
fs.writeFileSync(path.join(resumedDir, "state"), JSON.stringify("running"));
fs.writeFileSync(path.join(resumedDir, "pid"), String(process.pid));
fs.writeFileSync(path.join(resumedDir, "events"), JSON.stringify([0, "report", "Waiting on the resumed job"]) + "\n");
const history = [
  {
    type: "message",
    message: {
      role: "toolResult",
      toolName: "mcp__pi_delegate__pi_start",
      content: [
        {
          type: "text",
          text: JSON.stringify({ job: resumedId, state: "starting" }, null, 2),
        },
      ],
    },
  },
];
await handlers.session_start({}, { sessionManager: { getEntries: () => history } });
fs.writeFileSync(path.join(resumedDir, "state"), JSON.stringify("done"));
await new Promise((r) => setTimeout(r, 1300));
assert.equal(sent.length, 2, "resumed active job should notify when it finishes");
assert.match(sent[1].message.content, new RegExp(resumedId));
assert.match(sent[1].message.content, /done/);

// A queued job stays tracked until it eventually finishes.
const queuedId = "abcdef888888";
const queuedDir = path.join(jobs, "test", queuedId);
fs.mkdirSync(queuedDir, { recursive: true });
fs.writeFileSync(path.join(queuedDir, "meta"), JSON.stringify({ model: "q5", repo: tmp, project: "test" }));
fs.writeFileSync(path.join(queuedDir, "state"), JSON.stringify("queued"));
fs.writeFileSync(path.join(queuedDir, "events"), "");
const old = new Date(Date.now()-2*60*60*1000);
fs.utimesSync(path.join(queuedDir,"state"),old,old);
await handlers.tool_execution_end({
  toolName: "mcp__pi_delegate__pi_start",
  result: { content: [{ type: "text", text: JSON.stringify({ job: queuedId, state: "queued" }) }] },
});
await new Promise((r) => setTimeout(r, 900));
assert.equal(sent.length, 2, "queued job should not notify while queued");
fs.writeFileSync(path.join(queuedDir, "state"), JSON.stringify("running"));
fs.utimesSync(path.join(queuedDir,"state"),old,old);
await new Promise(r=>setTimeout(r,150));
assert.equal(sent.length,2,"long-running jobs need no pid heartbeat");
fs.writeFileSync(
  path.join(queuedDir, "events"),
  JSON.stringify([0, "assistant", "Queued job finished"]) + "\n",
);
fs.writeFileSync(path.join(queuedDir,"state.tmp"),JSON.stringify("done"));
fs.renameSync(path.join(queuedDir,"state.tmp"),path.join(queuedDir,"state"));
await new Promise((r) => setTimeout(r, 1300));
assert.equal(sent.length, 3, "queued job should notify once finished");
assert.match(sent[2].message.content, new RegExp(queuedId));

// Notifications wait until the agent is idle; work handled during a turn is not repeated.
const idleId = "abcdef999999";
const idleDir = path.join(jobs, "test", idleId);
fs.mkdirSync(idleDir, { recursive: true });
fs.writeFileSync(path.join(idleDir, "meta"), JSON.stringify({ model: "q5", repo: tmp, project: "test" }));
fs.writeFileSync(path.join(idleDir, "state"), JSON.stringify("running"));
fs.writeFileSync(path.join(idleDir, "pid"), String(process.pid));
fs.writeFileSync(path.join(idleDir, "events"), JSON.stringify([0, "report", "Idle gating"]) + "\n");
await handlers.tool_execution_end({
  toolName: "mcp__pi_delegate__pi_start",
  result: { content: [{ type: "text", text: JSON.stringify({ job: idleId, state: "starting" }) }] },
});
await handlers.agent_start();
fs.writeFileSync(path.join(idleDir, "state"), JSON.stringify("done"));
await new Promise((r) => setTimeout(r, 900));
assert.equal(sent.length, 3, "should not notify while the agent is busy");
await handlers.agent_settled();
await new Promise((r) => setTimeout(r, 100));
assert.equal(sent.length, 4, "should notify once idle");
assert.match(sent[3].message.content, new RegExp(idleId));

assert.ok(!active.includes("pi_wait"))
assert.ok((await handlers.tool_call({toolName:"mcp__pi_delegate__pi_wait"})).block)
const ack=await handlers.tool_result({toolName:"pi_start",content:[{type:"text",text:JSON.stringify({job:id,state:"queued"})}]})
assert.match(ack.content[1].text,/Notification armed/)
assert.deepEqual(active,["pi_start","pi_patch","read"])
assert.ok((await handlers.tool_call({toolName:"pi_inspect",input:{job:id}})).block)
await handlers.before_agent_start({systemPrompt:"",messageType:"user"})
assert.ok(active.includes("pi_inspect"))
const inspect={toolName:"pi_inspect",input:{job:id,wait:30}}
await handlers.tool_call(inspect)
assert.equal(inspect.input.wait,0)
const sleep=ms=>new Promise(r=>setTimeout(r,ms))
const ctx={mode:"tui",sessionManager:{getBranch:()=>history}}
await handlers.session_start({},ctx)
await sleep(850)
assert.equal(sent.length,5,"catch up completion while Pi was closed")
history.push({type:"custom_message",customType:"pi-delegate",details:sent.at(-1).message.details})
await handlers.session_start({},ctx)
await sleep(850)
assert.equal(sent.length,5,"a persisted notice must not replay")
fs.writeFileSync(path.join(resumedDir,"state"),JSON.stringify("waiting"))
fs.utimesSync(path.join(resumedDir,"state"),old,old)
await handlers.tool_execution_end({toolName:"pi_send",result:history[0].message})
await sleep(850)
assert.equal(sent.length,5,"dependency waits have no pid")
fs.writeFileSync(path.join(resumedDir,"state"),JSON.stringify("done"))
await sleep(850)
assert.equal(sent.length,6,"a resumed job should notify again")
// Reopen with two outstanding jobs and a stale interruption from the old notifier.
const replay = [resumedId,queuedId].map(job=>({type:"message",message:{
  role:"toolResult",toolName:"pi_start",content:[{type:"text",text:JSON.stringify({job,state:"queued"})}]
}}))
replay.push({type:"custom_message",customType:"pi-delegate",details:{jobs:[{job:queuedId,state:"interrupted"}]}})
await handlers.session_start({}, {mode:"rpc",sessionManager:{getBranch:()=>replay}})
await new Promise(r=>setImmediate(r))
assert.equal(sent.length,7)
assert.deepEqual(sent.at(-1).message.details.jobs.map(j=>j.job).sort(),[resumedId,queuedId].sort())
await handlers.session_shutdown()
for(const mode of ["print","json"]){
  active=[...available]
  await handlers.session_start({}, {mode})
  assert.ok(active.includes("pi_wait"))
  assert.equal(await handlers.tool_call({toolName:"pi_wait"}),undefined)
  await handlers.session_shutdown()
}
fs.rmSync(tmp, { recursive: true, force: true });
console.log("notify extension tests passed");
