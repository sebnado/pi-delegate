# Pi Delegate

Codex, standalone Pi or Claude Code delegates a task to Pi running on the same computer as your project. Pi edits a detached local Git worktree, runs your native tools and reports progress to the orchestrator. Model requests go to the GPU gateway. The optional harness reviewer can send limited action summaries to its provider. A Linux Strata gateway selects Q5, IQ4 or Flash Next. Windows needs neither SSH nor Docker.

## Windows quick start

For Pi alone, follow the [Pi Harness setup](https://github.com/sebnado/pi-harness) and run `.\setup.ps1 -Delegate -AddToPath`. That command fetches this client and registers it for Pi. No separate bridge checkout is needed. Use the instructions below for a development checkout or to register additional clients.

Use a trusted Git checkout with at least one commit. Install Pi Harness once using its setup.ps1 -AddToPath before running bridge setup. The Windows worker uses that same Pi package. Pass --harness C:\Pi to select a specific harness root. Install Git for Windows with Git Bash, Python 3.11 or newer with the py launcher, and Node.js 24 LTS with npm. If missing, install the relevant packages and reopen PowerShell.

```powershell
winget install -e --id Git.Git
winget install -e --id Python.Python.3.12
winget install -e --id OpenJS.NodeJS.LTS
```

On the configured GPU host, run `pi-gpu pair` from a private terminal. The output contains a reusable access token. Protect it like a password. Do not paste it into Codex, a command line or a repository.

Install once per Windows user. Run these commands from any PowerShell directory. You can switch projects without running setup again.

```powershell
$bridge = Join-Path $HOME "pi-delegate"
git clone https://github.com/sebnado/pi-delegate.git $bridge
py -3 "$bridge\setup_local.py"
py -3 "$bridge\setup_local.py" --check
```

If the bridge is already cloned, use `git -C $bridge pull --ff-only` in place of the clone command. Paste the setup code only into the hidden installer prompt. It links to the shared Pi Harness, prepares a Python environment, configures the provider and tools automatically, and registers the local stdio MCP server in the user's Codex configuration. Detected interactive clients also receive the user-level tools described below. The installer backs up an existing config.toml before adding a new entry. The connection settings and token are stored in `~/.pi-delegate/client.json`. Keep this file private.

Quit the Codex app completely, reopen the local project and try this prompt.

> Use the absolute path of the current Git checkout as project for pi_list and pi_start. Check pi_health. Verify local mode and a working route. Use pi_start with iq4 for a read-only task to identify this project's test command. In interactive Pi, end the turn and let the notification resume it. In clients without notifications use pi_wait. Check pi_patch for unexpected edits. Summarize the result without applying anything.

## Standalone Pi and Claude Code

Use the Pi Harness launcher for Pi. Never install a second global copy. Install Claude Code only if needed and reopen PowerShell.

```powershell
winget install -e --id Anthropic.ClaudeCode
```

For an existing native setup with the latest bridge installed, attach clients without changing the shared Pi runtime or entering a pairing code.

```powershell
Set-Location "$HOME\pi-delegate"
git pull --ff-only
py -3 .\setup_local.py --register-only --clients codex pi claude
pi.cmd mcp list
claude mcp get pi_delegate
```

Use the full setup without `--register-only` to install or update the bridge itself. By default setup registers Codex and any Pi or Claude Code CLI detected on PATH. Use `--clients` to limit registration. Omitting a client leaves its existing configuration alone. This targets Claude Code, not the separate Claude Desktop configuration.

Restart clients. From a trusted project run `pi.cmd`, use `/login openrouter` and `/model` to select a tool-capable model such as DeepSeek. Or start `claude` and sign in. Cloud providers can receive the prompts, worker output and code you share. Keep API keys out of prompts. Workers have separate job state and use the shared runtime with MCP disabled.

Interactive Pi and persistent RPC expose spawn_agent, send_message, list_agents, inspect_agent, agent_patch and cancel_agent. The tools select the current project and use Pi's nested tool API to preserve MCP permissions. Use /agents to see session workers without a model request. The job ID also identifies the saved conversation. Send a message with mode resume to continue it. A paused harness goal holds notifications until resumed or cleared. Other clients and one-shot Pi retain the original MCP interface.

The installer adds a user skill for Pi and Claude Code. For Pi it also installs the `pi-delegate-notify` extension in `~/.pi/agent/extensions`, which wakes an idle Pi session when a tracked worker reaches `done`, `failed`, `cancelled`, `interrupted` or `needs_input`. The extension watches each tracked job directory for state changes, with no polling timer or model calls while idle. Only the bridge records interruptions. An old queue entry or a quiet worker never times out in the notifier. Leave Pi open for automatic follow-up, or use `pi --resume` to reopen the same session branch and receive missed results. One-shot print and JSON processes cannot receive later messages. Try either command in the respective client.

- Pi — `/skill:pi-delegate Ask IQ4 to identify the test command without editing files. Verify its answer and check the patch.`
- Claude Code — `/pi-delegate List this project's workers and inspect the latest result without starting another job.`

Workers default to Q5. Jobs and worktrees are shared by all clients on this Windows account. Conversations are separate. Coordinate supervision to avoid duplicate work. To disconnect use `pi.cmd mcp remove pi_delegate` or `claude mcp remove pi_delegate --scope user`, then remove the corresponding `skills/pi-delegate` directory under the client configuration directory if no longer needed.

## Connectivity

Routes are tried in configured order before each model call. The gateway certificate fingerprint is verified before the token or prompt is sent. Each client can override the addresses, order and ports independently, provided the routes reach the same certificate. For example, in PowerShell:

```powershell
py -3 "$bridge\setup_local.py" --endpoint https://gpu.lan:8090 --endpoint https://gpu.example.ts.net:9443
```

Use an actual listening port or a TCP port mapping. TLS-terminating proxies with a different certificate won't match. The first reachable pinned endpoint wins. A dropped in-flight stream may require resuming the job. The bridge does not replay a partially submitted request on another route. Run `--check` to verify that the installed MCP client answers pings and lists jobs during an active poll, then check every route. This uses a temporary test session and no inference. One working route is sufficient. Use `--pair` to replace credentials. Re-run setup only to update the harness or connection settings. Existing native installations keep their saved pairing and migrate the previous project’s session metadata. Finish active jobs before updating.

## Workflow

- `pi_list` lists saved jobs across all local repositories. Pass an absolute project path to filter by checkout. `pi_health` probes routes without switching models.
- `pi_start` takes project, task and model (`q5`, `iq4`, `flash`). Pass an absolute path to the current trusted Git checkout or one of its subdirectories. The bridge resolves the root independently for each request. Q5 is the default. Jobs use native 256K context, up to 32K output and high thinking. A new worktree starts at HEAD. Uncommitted files and untracked dependencies are omitted. No repository upload occurs. Model prompts, file excerpts and tool outputs can contain source and private data.
- Optional `context` forwards a concise summary of relevant parent decisions, constraints and files; `priority` (higher runs first) orders queued jobs; `depends_on` lists job IDs that must finish with state `done` before the job starts. Root `AGENTS.md` and `CLAUDE.md` from the worktree are always attached as repository instructions. In Pi sessions the notification extension auto-attaches a short session digest when `context` is omitted. Context and instructions are capped before being sent to the worker.
- Local jobs are scheduled one at a time per Windows user so the shared GPU is not oversubscribed or switched mid-job. Waiting jobs show `queued`, `waiting` (dependencies) or `blocked` (a dependency failed) and are cancellable with `pi_cancel`. Among eligible jobs the scheduler runs higher priority first, then jobs matching the model that ran last, then oldest first. It resumes the next job automatically when a worker finishes.
- Jobs stay bound to the original checkout by ID. Pass the optional `project` argument on subsequent calls to reject a mismatched job ID. Each repository has its own job directory. The legacy SSH mode still uses its registered project.
- `pi_inspect` reads events, shell activity, assistant replies, reports, state and per-job `usage` (requests, input/output/reasoning/cache tokens, durationMs, outputTps) accumulated from Pi's session usage across resumes. Pass the returned cursor and wait up to 40 seconds. Use cursor -5 for recent entries. For completed jobs, start with the notification summary. Request further pages only if needed.
- `pi_wait` blocks until any listed job (or any active job when omitted) reaches `done`, `failed`, `cancelled`, `interrupted`, `needs_input` or `blocked`, capped at 40 seconds. It replaces repeated polling. In interactive Pi and persistent RPC, the extension hides `pi_wait` and wakes the parent once when a tracked worker settles. After dispatch, continue independent work or end the turn. Queued and dependency-waiting jobs require no model calls. One-shot print/JSON and other clients can still use `pi_wait`. A worker that needs a decision calls `report` with `blocked=true` and ends its turn in state `needs_input`.
- `pi_send` supports steer after the current step, follow_up after the turn, and resume with persisted history and files. It accepts the same optional `context` and `priority` arguments. `pi_cancel` requests an abort or removes a queued/waiting/blocked job. Model loading and long commands can delay cancellation.
- `pi_patch` exports a cumulative patch from the original commit and checks it against your main checkout. It uses a separate Git index. Review the full file including new files and run tests before integrating. No automatic merge. Patches above 16 MiB require direct worktree review.
- Jobs, transcripts and worktrees persist in `~/.pi-delegate/jobs`. A detached worker can continue while the PC is awake. After shutdown, inspect and resume interrupted jobs. Remove finished worktrees with `git worktree remove` only once changes are safe.

**Trust boundary.** Default and --network harness launches create sandboxed Windows workers with MXC and shell networking disabled. Explicit pi --trusted launches create new local workers with reviewed native tools and full user network access. Approval requests stop execution of that action and notify the parent through needs_input. Native review cannot isolate scripts and their subprocesses. Explicit pi --yolo bypasses harness review and MXC for new local jobs. Only --yolo may steer or resume those jobs. Only use trusted mode with trusted projects and tasks. Jobs retain their access mode across queueing and resume. Older jobs stay sandboxed. A trusted job needs --trusted or --yolo to steer or resume and keeps its tool review in either case. For ignored inputs supply the absolute original path. Keep edits in the worker worktree for patch review. Changes elsewhere are outside the patch. Trusted host services include the bridge, Git, model connections and the configured approval reviewer. Use trusted projects and keep secrets out of prompts.

## Linux gateway

This is a host-specific adapter for an existing Strata installation. See the [host prerequisites](SSH.md#linux-host) for wrapper commands and credential locations in server.py. Native client mode does not need Pi, Docker or SSH on the GPU host. It uses Python 3.11+, OpenSSL, tmux, ss and the configured model launchers. The server handles only authenticated health checks and chat completions. It cannot accept project archives or arbitrary shell commands via HTTPS.

From the checkout, substitute the actual private addresses on your interfaces.

```bash
./pi-gpu configure 8090 LAN_IP TAILSCALE_IP
./pi-gpu start
./pi-gpu status
./pi-gpu pair
```

The launcher runs visibly in the pi-inference tmux session. Start it again after reboot. Stop with Ctrl+C in that session. Reconfigure and restart if an interface address changes. Re-pair or update affected client routes. The credential and certificate files live under ~/.config/pi-delegate. The self-signed certificate lasts two years. To revoke all clients, stop the service, move the token file out of that directory, restart and re-pair. Restrict access to trusted networks. Avoid public port forwarding.

Model changes affect all users of the shared GPU. The gateway rejects conflicting active inference requests. It does not reserve a model between tool calls. Coordinate models to avoid reloads. The last selected profile stays loaded.

## Updating an existing Windows installation

Finish active jobs before updating. Full setup updates the Python client and dependencies and uses the shared Pi installation. To repoint an existing paired client, use `py -3 .\setup_local.py --link-only --harness C:\Pi`. To change the Pi version, run `pi update` through the harness launcher. Avoid global npm installs.

```powershell
git pull --ff-only
py -3 .\setup_local.py
py -3 .\setup_local.py --check
```

Restart all connected clients so they open fresh MCP connections. If a tool call ever times out, use `pi_list` and `pi_inspect` to check the existing job before resubmitting it. The worker runs in a separate process.

## Maintenance

Run `python -m unittest test_local` in the client virtual environment for offline route and patch tests. To uninstall, cancel active jobs, remove the pi_delegate entry in Codex config.toml and restart Codex. Preserve any unmerged worktrees. The [legacy SSH workflow](SSH.md) remains available via install.py and uses the same MCP registration. Choose one mode per client.
