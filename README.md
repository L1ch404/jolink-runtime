# joLink Runtime

<!-- mcp-name: io.github.L1ch404/jolink-runtime -->

English | [简体中文](README.zh-CN.md)

**A lightweight, headless Java IDE for AI coding agents.**

Closing the loop for autonomous Java development.

> **Design principle:** Everything exists to reduce uncertainty for the LLM.

joLink does not provide an editor UI. Instead, it exposes incremental compilation,
testing, application startup and breakpoint debugging through MCP to the coding
agent you already use—so it can run the code, inspect real state, and verify its
own changes.

Persistent compilation state and HotSwap reduce repeated full rebuilds and JVM
restarts. When tests, logs and endpoint responses are not enough, the agent can
use breakpoints and inspect exception events, stack frames and variables.

Free and local. It does not require a joLink account, model API key, inference
provider, or separate agent application.

## Install

1. Open a **new chat** in your coding agent.
2. Click the copy button in the code block below, paste the entire prompt into that chat, and send it.

```text
Follow this guide:
https://github.com/L1ch404/jolink-runtime/blob/main/INSTALL.md
Read the common steps and only the linked guide for my current client. Install joLink MCP.
Enable the optional local Java discovery hook for this agent: remind on prompts 1, 6, 11, … or at session start if per-prompt context is unsupported.
Install only supported components at user scope. Preserve existing settings and do not write global rules.
Check the saved configuration and selected components. If review or reload is needed, stop and tell me what to do.
Leave connection and loading checks to a new chat.
```

> [!NOTE]
> On supported clients, this prompt registers a user-level command hook. It checks the local workspace
> for Maven, Gradle or Java source directories and adds a short hint on the schedule above.
> It does not store or send conversations or run tests.
> On startup, joLink refreshes only installed, unmodified hook scripts from the package. It does not change client settings.

3. Review the hook if prompted. Reconnect MCP or restart the client as needed, then open a new chat in a Java project:

```text
Verify the existing joLink MCP in this client without reinstalling it.
Call the joLink status tool exposed by this client once.
If installed, check the discovery hook's review and execution status through the client's hook list or logs.
If anything cannot be confirmed, report it and stop; do not write a standalone verification script.
Do not start applications or run tests.
```

The guide covers Codex, Claude Code, Cursor, VS Code/Copilot, CodeBuddy, Gemini CLI, OpenCode, Cline, Roo Code, Windsurf and Kiro.
MCP runs via `uvx jolink-runtime@latest`.
The [discovery hook](src/jolink_runtime/discovery_hook.py) offers reminders, not a connection check.
Clients without a suitable hook can still use MCP. Existing global rules from older installs are left untouched.

For Chinese instructions, use [the Chinese installation guide](https://github.com/L1ch404/jolink-runtime/blob/main/INSTALL.zh-CN.md).

## Why joLink


### When NOT to use joLink

If your project is small and `mvn test` finishes in 3–5 seconds, **do not use joLink**. Letting your coding agent run standard Maven/Gradle commands directly in the terminal is simpler and has zero background overhead.

**joLink is built specifically for heavy Java codebases and constrained machines:**
- Full `mvn test` or multi-module builds take **minutes** instead of seconds;
- Cold-starting your Spring Boot application takes **30+ seconds** per edit-verify loop;
- Your coding agent needs to run inside a **headless Linux environment or sandbox** without a full desktop IDE.

In those codebases, persistent JDT compilation and HotSwap cut isolated test runs from **2–3 minutes down to ~15 seconds**, and method-body edits to **around 1 second**.

Coding agents are good at reading and changing code, but they can become stuck
in a loop of static assumptions:

```text
analyze
-> patch
-> assume the patch works
-> patch again
```

joLink adds the missing runtime feedback loop:

```text
analyze
-> change
-> run
-> observe
-> update the hypothesis
-> change again if necessary
```

This is useful when:

- the Java application is not running yet;
- a code change needs to be verified against real behavior;
- repeated patches have not solved the problem;
- endpoint results do not match the source-code interpretation;
- logs or tests are insufficient to explain the executed path;
- business naming is inconsistent and static search cannot find the relevant
  code;
- deeper runtime evidence such as breakpoints, stacks, or variables is needed.

The goal is not to use a debugger for every problem.

Start with the cheapest useful evidence:

```text
application status
-> logs and actual outputs
-> exception events
-> executed path
-> breakpoints, stack frames, and variables
```

Debug deeper only when necessary.

## What it can do

Reconnect your MCP client after upgrading: V2 replaces the old four-tool API.

- For a compile-only check, call `java_compile` with `project_path` (main sources) or add `scope: "test"` (main and test sources). Tests and application commands already compile changes; no separate compile is required.
- Run selected tests with `java_run_tests`; cancel a specific run with `java_cancel_tests`.
- Launch with `java_start_app`. Apply edits with `java_apply_changes`, force a fresh JVM with `java_restart_app`, or stop with `java_stop_app`.
- Use `java_status` for state or an operation result, `java_logs` for log tails and `java_list_processes` for local JVM discovery.
- Use `java_debugger` for local attach/detach, breakpoints, exception watches, stacks, variables, expression evaluation and resume.
- Use `java_project_config` to read, save or reset defaults. You don't need to configure every project first.

Example `java_run_tests` request (no app launch or changed-file list required):

```json
{"project_path":"/path/to/project","tests":["example.ServiceTest#works"]}
```

Check `passed`: an assertion failure can have `ok:true`. Failures come with evidence.
`java_logs({"source":"test"})` reads the current or latest test in this session.
Use the returned `test_run_id` to query a specific run or cancel it.

Example `java_start_app` request:

```json
{"project_path":"/path/to/project","main_class":"example.App","ready_port":8080}
```

An unambiguous project may need just its path. Use `issues` to fill missing inputs.
Save `build_jdk_home`, `app_jdk_home` and `test_jdk_home` separately as needed.
Use `scope:"session"` for temporary settings or `reset:["test_jdk_home"]` to remove a default.

## Demo

**From an unexpected API response to runtime investigation.**

Reading source code tells an agent what might happen. Running the application
and inspecting its state helps the agent check what actually happens.

The screenshots below show a debugging example: an agent starts a Java
application, checks an endpoint, notices an unexpected result, and uses
joLink to investigate the execution path.

> This is a constructed demonstration scenario, not a record of an actual business incident.
> Some sensitive information in the screenshots has been redacted for privacy.

### 1. Start the application and check the actual response

The agent uses `java_start_app` to launch the application and `java_status`
to check its state, then sends an HTTP request to a sample risk-scoring endpoint.

For `score=80`, the expected category is `High Risk`, but the agent reports
`Medium Risk`. It checks additional boundary values before investigating further.

![Agent launching a Java application and checking an unexpected endpoint response](docs/images/demo-launch-and-check.png)

### 2. Set a breakpoint and inspect runtime variables

The agent uses `java_debugger` to set a breakpoint on the `Medium Risk` branch,
triggers another request, and inspects the variables after the breakpoint is hit.

The conversation shows `score=80` while execution is in the `Medium Risk`
branch. This gives the agent runtime evidence to investigate its
boundary-condition hypothesis, rather than relying only on source-code assumptions.

![Agent using a breakpoint and runtime variables to investigate a boundary-condition issue](docs/images/demo-breakpoint-and-variables.png)

This example demonstrates application startup and runtime investigation.
It is not a Fast Test performance benchmark; the screenshots cover the
investigation stage, not the subsequent fix and re-verification.

## Private diagnostics

joLink keeps stdout exclusively for MCP JSON-RPC. Python lifecycle logs and
tracebacks are also written to a bounded private rotating file:

```text
Windows: %LOCALAPPDATA%\jolink-runtime\logs\mcp.log
macOS/Linux: $XDG_CACHE_HOME/jolink-runtime/logs/mcp.log
               or ~/.cache/jolink-runtime/logs/mcp.log
```

`status` does not return `mcp.log` paths or logging configuration, even with `detail=true`.
Read the local file at the path above when diagnosing joLink itself. A diagnostic-file
failure never prevents the MCP server from starting. The file is limited to
4 MiB with three rotated backups; stdout remains untouched.

On failure, start with the returned `diagnostic` or the operation summary in
`java_status({})`. If `outcome=unknown`, the operation may already
have taken effect. Verify behavior before repeating an evaluation or HotSwap.
When present, `diagnostic_file` points to a local `summary.json`, not a public report.

Use the bundled `jolink-diagnostics` command to draft a GitHub issue. From the
repository root, run this against the current checkout:

```sh
uvx --from . jolink-diagnostics "/path/to/summary.json" --output issue.md
```

The command reads selected fields from the index only. It does not include raw
logs, source, expressions or local paths, and never uploads anything. Omit
`--output` to preview. Review the draft and add reproduction steps and expected
behavior before sharing.

Use `java_status({})` for a session overview. Follow the returned `next_action` for
a pending operation. Add `detail:true` to the query for retained evidence without
repeating work. Use `java_logs({"source":"build"})` for build logs; omit `source` for application logs.

Pending replies and detailed results may include `previous_startup_ms`: the prior successful JVM
startup duration saved locally for the same launch, captured before
the new operation. It excludes Probe/JDT compilation. With `ready_port` it
measures startup through observed TCP readiness; otherwise it only measures JVM/
JDWP startup. HotSwap and failed startups do not replace this observation.
It is written once when startup succeeds to a small JSON file under the joLink
cache's `startup-timings/` directory. Stop, a new conversation or an MCP restart
does not discard it. The next launch reads that file; no expiry, build-input
validation or repeated status writes are involved. An unseen launch returns
`null`. Treat it as a waiting reference, not a prediction or a readiness check.

Set `JOLINK_LOG_LEVEL` in the MCP server's environment and restart it:
`WARNING` (default) keeps warnings/errors only; `INFO` records JDT
cache/source/build/save summaries and native FULL fallback reasons;
`DEBUG` also retains detailed Worker output; `ERROR` keeps errors only;
`OFF` disables joLink diagnostic logging. Application logs and tool results are
unaffected. The Worker uses a fixed incremental propagation limit of 10 rounds.
See [JDT build diagnostics](docs/jdt-build-diagnostics.zh-CN.md).

The public actions are:

```text
launch
stop
restart
attach
detach
breakpoint
exception
wait_event
threads
stack
variables
resume
cleanup
processes / status / logs
```

These actions support:

- launching a Java application as an owned JVM process;
- launching a Maven/Gradle project with `project_path` and `main_class`, or
  optionally importing an IntelliJ IDEA Application/Spring Boot configuration,
  exporting its Build World without running Maven/Gradle compilation, compiling
  with JDT before JVM startup, and launching without packaging a fat JAR;
- stopping or restarting an application after code changes;
- compiling detected edits in a persistent private JDT session and applying
  compatible loaded class definitions with HotSwap;
- inspecting application status and logs;
- attaching to an already-running local JVM;
- setting semantic breakpoints and exception watches;
- waiting for runtime events;
- inspecting threads, stack frames, and variables;
- resuming suspended execution;
- cleaning up debug state safely.

## Current status

Current package version:

```text
0.1.0a14
```

Status:

```text
Alpha / controlled dogfood
```

The first adapter targets local Java applications through JDWP.

The current MCP implementation includes:

- stdio transport;
- stdout reserved exclusively for MCP protocol messages;
- JSON `TextContent` with matching `structuredContent`;
- Runtime `ok=false` mapped to MCP `isError=true`;
- cancellable `wait_event`;
- optional two-phase waiting with `arm` and `await`;
- an optional loopback HTTP trigger started only after JDWP is armed, with a
  one-call `blocking` shortcut or explicit `arm`/`await`;
- wait-scoped JDWP requests;
- ownership-aware shutdown;
- automatic cleanup and resume paths;
- persistent JDWP packet framing across short polling timeouts.

The current two-phase implementation is intended for controlled dogfood.
Known cancellation, cleanup-preemption, handle-publication, and response
delivery limitations are tracked in:

[`docs/stage-2.1.2-lifecycle-backlog.md`](docs/archive/stage-2.1.2-lifecycle-backlog.md)

Do not use this alpha release for unattended production JVM debugging.

## Requirements

- JDK 8 or newer
- [uv](https://docs.astral.sh/uv/)

`uv` manages the Python environment automatically. A separate Python
installation is normally not required.

Confirm the requirements with:

```bash
java -version
uv --version
```

## Quick start

After the MCP server is connected, confirm that these tools are available:

```text
java_start_app
java_stop_app
java_restart_app
java_apply_changes
java_compile
java_run_tests
java_cancel_tests
java_status
java_logs
java_list_processes
java_project_config
java_debugger
```

Open a local Java project and ask the coding agent:

```text
Use joLink to start this Java application, inspect its status and logs,
and verify the latest code changes against real runtime behavior.
```

For a problem that has already survived multiple attempted fixes:

```text
Do not apply another speculative patch yet.

Use joLink to run the current Java application and collect actual runtime
evidence. Start with status, logs, tests, and actual outputs. Re-evaluate the
root-cause hypothesis before changing the code again.
```

For deeper investigation:

```text
Use joLink to reproduce this issue.

Start with actual outputs and logs. If that evidence is insufficient, use a
breakpoint or exception watch, inspect the relevant stack frames and variables,
then resume or clean up the suspended JVM.
```

joLink starts and observes the Java application. The coding agent may use its
normal HTTP, terminal, browser, or testing tools to trigger the scenario.

For a method-body edit in an application launched with `project_path`, the
agent can avoid a full Maven rebuild/restart:

```text
java_apply_changes({})
-> if updating, wait and follow next_action
-> trigger a fresh request and verify the new runtime behavior
```

`java_apply_changes` detects edits and prefers HotSwap; an incompatible change can
restart the JVM. No changes leave the JVM alone. Use `java_restart_app` when
initialization must run again. Check `method`; do not repeat an update whose
outcome is unknown. Completed builds immediately save JDT state and source indexes
in the local persistent workspace. There are no extra class-output copies.
HotSwap does not rerun initialization or refresh Spring metadata; verify with a
fresh request. Breakpoints in redefined classes become stale and must be reset.

The locked JDT Worker is installed into a content-addressed user cache on
first use. Valid Eclipse bundles are reused from older joLink caches; missing
bundles are downloaded and verified, while the product Worker and Equinox
configuration ship inside the Python package. A changed build configuration or
unavailable session refreshes via the existing project launch path. Use
`java_restart_app` when startup/framework state must be recreated.

The product uses Eclipse 4.40 / JDT 3.46 with matching APT bundles. Its Worker
targets Java 17 bytecode and defaults to a private, pinned Temurin 21 JRE,
installed once in the user cache. Maven/Gradle and application/test JVMs keep
their project JDKs. `JOLINK_WORKER_JAVA_HOME` can select a corporate-provided
compatible 64-bit Java runtime instead, including a full JDK for processors that
need JDK-only APIs. MCP prefetches the pinned Lombok 1.18.48 agent in the
background at startup. Only JDT builds using Lombok load it. Project dependencies and native builds are
unchanged. Generated annotations and Jackson properties may differ; verify
contract-sensitive behavior with the native build. See
[JDT 3.46 and private Worker runtime](docs/jdt-346-upgrade.zh-CN.md) for offline setup
and actual compatibility results.

First-time JRE, Eclipse and Lombok downloads use their pinned official URLs by default.
With `JOLINK_DOWNLOAD_MIRROR=cn`, the Worker JRE uses the joLink mirror at
`https://7355608.net/jolink/assets` first, while Eclipse JARs use TUNA first.
Both fall back to the other mirror and then to the official source. Lombok
tries Aliyun, Huawei Cloud and then Maven Central in this mode.
A custom mirror base URL uses that mirror followed by upstream; `official`
(or an empty value) uses upstream only. No IP/geolocation detection is performed.
Existing SHA256 checks and installed caches are unaffected. The joLink mirror
logs download requests, including source IPs, for troubleshooting and statistics.
See [runtime mirror setup](docs/runtime-download-mirror.zh-CN.md).

The imported IDEA Make/Build flag does not cause Maven or Gradle compilation.
On the first launch, the Probe exports compiler/runtime facts and JDT performs
FULL compilation. Later launches reuse the persisted Probe model and use saved
source size/mtime to detect edits. Changes to tracked Maven/Gradle configuration
refresh the model. Untracked external scripts and hidden inputs remain recorded
in the [compatibility follow-up](docs/java-compatibility-followup-2026-09.md);
cache deletion is not a routine startup or installation step.

See [JDT-first startup](docs/jdt-first-launch.zh-CN.md) for the current
single-module startup and cache behavior.

## Typical workflow

A normal verification flow looks like this:

```text
read the code
-> change the code
-> java_start_app(project_path=..., ready_port=<application port>)
-> if still starting, follow next_action to wait for the same launch
-> if startup_state=failed, inspect java_logs({})
-> trigger a test or endpoint
-> inspect the actual result
-> update the diagnosis
```

A deeper debugging flow looks like this:

```text
run or attach
-> for an owned HTTP application, confirm startup_state=ready
-> configure a breakpoint or exception watch
-> for a managed local HTTP request:
   wait_event(wait_mode=blocking, http_trigger=...)
-> otherwise:
   wait_event(wait_mode=arm)
   -> trigger the scenario after status=armed
   -> wait_event(wait_mode=await, wait_handle=...)
-> inspect stack frames and variables
-> resume or cleanup
```

For a local HTTP endpoint, `blocking` composes the existing
`arm -> trigger -> await` lifecycle into one call:

```json
{
  "action": "wait_event",
  "wait_mode": "blocking",
  "timeout_seconds": 30,
  "http_trigger": {
    "method": "POST",
    "url": "http://127.0.0.1:8080/example",
    "json_body": {"id": 1},
    "timeout_seconds": 30
  }
}
```

Use explicit `arm` followed by `await` when an external action must occur
between arming and observation. A terminal result consumes its `wait_handle`;
the handle observes Runtime events and is not an HTTP-response handle.

For an HTTP application launched by joLink, distinguish process/debugger
startup from application TCP readiness:

```json
{
  "action": "launch",
  "jar_path": "target/app.jar",
  "jdwp_port": 5005,
  "ready_port": 8080,
  "timeout_seconds": 30
}
```

Compilation, tests, launches, updates and restarts wait up to 45 seconds by default.
`wait_seconds` caps that wait at 45 seconds; zero returns after submission.
If work continues, follow `next_action`: `java_status` with one operation ID
waits for that same result for up to 45 seconds. Use `wait_seconds: 0` for an
immediate check. A status request without an ID always returns an overview immediately.
Do not resubmit the task. The test runner's separate 300-second execution limit is unchanged.

If another build or test holds the workspace for about two seconds, the initial
app request can return early with `waiting_for`. Follow the app's ID to keep waiting.
Clients requesting MCP progress can display updates during the call. These
notifications do not extend joLink's wait or guarantee a longer client timeout.

Direct JAR/classpath launches still perform their existing process creation
and JDWP handshake before returning a task observation. `wait_seconds=0` skips the
additional readiness wait; it does not make that initial handshake asynchronous.
If the process is alive but the application port is not accepting connections,
the result remains successful with `startup_state=starting`; the process is
kept alive and a `next_action` pointing to `java_status`. If no ID was returned,
pause between queries (for example, with sleep or PowerShell Start-Sleep). Each later query probes the stored
port again. `startup_state=ready` means only that the configured loopback TCP
port accepted a connection; it does not prove that every dependency, cache, or
business endpoint is healthy.

When `ready_port` is omitted, joLink reports `startup_state=unverified` rather
than claiming application readiness. An HTTP trigger remains allowed for
attached and otherwise unverified JVMs, but its result includes a warning.
When configured readiness is still `starting`, joLink rejects an HTTP trigger
without sending it.

## Runtime safety

joLink `0.1.0a14` is designed for local, trusted development environments.

Current safety boundaries:

- MCP transport is stdio;
- JDWP access is limited to local JVMs;
- one joLink server controls one Java target at a time;
- a JVM launched by joLink is treated as an owned process;
- an owned JVM may be stopped by joLink;
- an externally started JVM is attached, resumed, and detached;
- an attached JVM is never intentionally terminated;
- raw JDWP requests are armed only while a waiter owns them; logical
  breakpoint and exception definitions persist until removed or cleaned up;
- built-in HTTP triggers accept only `http://127.0.0.1`, do not use environment
  proxies or redirects, and never return the request URL, headers, body, or
  their raw values in validation errors;
- a configured `ready_port` must be unused before launch and must differ from
  the JDWP port; the TCP probe is local and does not send an application
  request;
- `response_headers_received` reports only the HTTP status/response headers;
  joLink does not read or return the response body;
- cancelling an HTTP client wait closes joLink's side of the connection but
  cannot guarantee that server-side business work has been undone;
- successful `cleanup` includes its own debug-state verification;
  a separate HTTP cleanup state may remain `settling` without delaying JVM
  cleanup;
- after receiving a `suspension_id`, the agent must call `resume` or
  `cleanup`.

Do not expose the JDWP port to an untrusted network.

Do not use the current alpha release for remote or production debugging.

## Client notes

### CodeBuddy

Some current CodeBuddy environments may initially display:

```text
Description: No description
```

Use the host's tool-definition loading/search facility to obtain the actual schema.
Do not infer arguments from a tool name alone. Follow the
[installation guide](https://github.com/L1ch404/jolink-runtime/blob/main/INSTALL.md) for the specific CodeBuddy surface (CLI, IDE or
editor plugin), rather than assuming their configuration files are interchangeable.

## Development

Clone the repository and install development dependencies:

```bash
uv sync --extra dev --locked
```

Run the default test suite:

```bash
uv run pytest
```

Run the stdio server from the source checkout:

```bash
uv run jolink-runtime
```

Equivalent module entry point:

```bash
uv run python -m jolink_runtime.transport.stdio
```

A generic MCP client configuration can launch it directly from a checkout:

```json
{
  "mcpServers": {
    "jolink-runtime": {
      "command": "uv",
      "args": [
        "--directory",
        "/absolute/path/to/jolink-runtime",
        "run",
        "jolink-runtime"
      ]
    }
  }
}
```

## Tests

After changing joLink source, do not kill an MCP server and assume an existing
host tool handle will reconnect. Start a fresh server from the current
worktree through the real stdio protocol:

```bash
uv run python scripts/jolink_mcp_dev_client.py
```

The client prints the Git commit, dirty-worktree state, source fingerprint,
Python executable, and stderr path before accepting JSONL `tools/call`
requests. Send `{"command":"quit"}` to close the client and trigger normal
server cleanup. This is the canonical interactive verification path for
uncommitted code; a Codex/IDE MCP connection should be established only after
the code under test is frozen.

The real subprocess acceptance test exercises the MCP stdio boundary:

```bash
uv run pytest -q tests/e2e/test_stdio_mcp.py
```

It performs:

```text
initialize
-> tools/list
-> java_status({})
-> close the stdio client
-> wait for the server process to exit
```

The heavier real MCP/JVM suite is opt-in locally:

```bash
JOLINK_RUN_MCP_JAVA_E2E=1 \
  uv run pytest -q -m mcp_java_e2e tests/e2e/test_stdio_mcp_java.py
```

The managed Temurin 21 Worker and Java 8 application lifecycle have standalone
deep validators (Worker runtime and application/target JDK are different roles):

```bash
uv run python scripts/validate_jdt_worker_matrix.py \
  --target-java-home <jdk8> \
  --worker-java-home <jdk21>

uv run python scripts/validate_jdt8_product_mcp.py \
  --jdk8-home <jdk8> \
  --maven-home <maven-home>

JOLINK_RUN_FAST_TEST_E2E=1 \
JOLINK_FAST_TEST_JAVA8_HOME=<jdk8> \
  uv run pytest -q -m fast_test_e2e \
  tests/e2e/test_fast_test_product.py

uv run python scripts/validate_fast_test_build_jdk_matrix.py \
  --target-java8-home <jdk8> \
  --build-java-home <jdk8> \
  --build-java-home <jdk11> \
  --build-java-home <jdk17>

uv run python scripts/build_jdt_worker_release.py \
  --java-home <jdk8> \
  --maven <maven-executable> \
  --gradle <gradle-executable>
```

The canonical CI environment for the heavier suite is:

```text
Linux
Python 3.11
Application/target JDK 8/11/17/21; managed Worker JRE 21
```

## Contracts

See [current documentation](docs/README.md), [product Java sources and builds](java/README.md),
and [historical research records](docs/archive/README.md). Archived experiment
commands and limits are not the current product interface.

- [MCP V2 tool definitions](docs/mcp-interaction-design-v2/tools-v2.json) · [Protocol design (Chinese)](docs/mcp-interaction-design-v2.zh-CN.md)
- Runtime lineage 2.4.0:
  [`docs/runtime-lineage-contract-2.4.0.md`](docs/runtime-lineage-contract-2.4.0.md)

## License

joLink's own code is [MIT-licensed](LICENSE). Downloaded Eclipse/Temurin runtimes
and installed Python dependencies retain their own licenses. See
[third-party notices and corresponding sources](THIRD_PARTY_NOTICES.md).
Offline runtime kits must be accompanied by the matching source kit and notices.
