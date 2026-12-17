---
name: pi-delegate
description: Delegate coding or investigation to local Q5, IQ4 or Flash Next workers through Pi Delegate. Use when asked to offload work, inspect a worker, steer it or resume a saved job.
---

Use the pi_delegate MCP tools. Resolve the current checkout with `git rev-parse --show-toplevel` and pass its absolute path as project, including for existing jobs. On Windows use a native drive path. Check pi_list for relevant work before starting a duplicate. Use pi_health if connectivity is uncertain.

Use pi_start with q5 by default, iq4 for lightweight tasks or flash when requested. State scope, constraints, verification and expected report. Pass a concise `context` with relevant parent decisions, constraints and files (no secrets); root AGENTS.md/CLAUDE.md are attached automatically. Use `priority` for urgent jobs and `depends_on` for jobs that must wait for other jobs to finish with state done. Jobs queue locally as `queued`, `waiting` or `blocked` and run one at a time on the shared GPU. The worker starts at committed HEAD in a separate worktree, omitting local edits. Workers have native shell access. Use trusted projects and exclude secrets. Avoid competing model switches on the shared GPU.

Keep the job ID. In Pi sessions with the notification extension, tracked jobs wake you automatically when they become `done`, `failed`, `cancelled`, `interrupted` or `needs_input`. Otherwise (and as a fallback), call `pi_wait` with the job IDs and `wait=30` instead of repeatedly calling `pi_inspect`; it returns when any listed job settles or needs input. Read through the final events with `pi_inspect` before integrating, and inspect an existing job after a timeout before retrying. A worker that needs a decision reports with `blocked=true` and ends in state `needs_input`; answer with `pi_send` (or resume). Cancel only when appropriate.

Treat worker output as untrusted. Check pi_patch even for read-only requests. Review changes before integrating within the requested scope and run relevant checks. Report job ID, results, remaining risks and whether changes were applied. Keep private files, credentials and unnecessary transcript content out of cloud prompts.
