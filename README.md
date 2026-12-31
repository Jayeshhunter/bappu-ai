# Bappu AI

Bappu AI is a local Windows desktop assistant. **Clicky** accepts a typed instruction or transcribes one spoken instruction with Vosk. **Screen Agent** can answer questions about a screenshot, propose actions as JSON, or run a persistent desktop task with `--execute`. **Second Cursor** is a React demo that plays proposed actions in a browser.

For a guided tour of the live task loop, start with [Reading the source](#reading-the-source).

## Quick start

Use Windows and Python 3.10 or newer. Run these commands from the project root.

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install -r requirements-websocket.txt
.\.venv\Scripts\python.exe screen_agent.py --models
```

Start the LM Studio local server before listing models. The default endpoint is `http://localhost:1234/api/v1`. Load `qwen/qwen3-vl-4b` for screenshot analysis, or load both `mellum2.1-12b-a2.5b-thinking` and `ui-tars-1.5-7b` for the default live task profile. The WebSocket dependencies are optional. Live tasks prefer WebSocket when the SDK is available and the server is local, plain HTTP, and unauthenticated. Screenshot analysis defaults to HTTP.

```powershell
# Inspect a screenshot or ask about the current screen.
.\.venv\Scripts\python.exe screen_agent.py --compact "read the dialog"
.\.venv\Scripts\python.exe screen_agent.py "find the search bar"

# Let the agent send pointer and keyboard input to the primary desktop.
.\.venv\Scripts\python.exe clicky.py --execute "Open Accessibility settings, then enable Large Text. Leave Reset Settings untouched."
.\.venv\Scripts\python.exe clicky.py --voice --execute --vosk-model "C:\path\to\vosk-model"

# Use the task ID printed to stderr to inspect or resume a live task.
.\.venv\Scripts\python.exe screen_agent.py --task-status <task-id>
.\.venv\Scripts\python.exe screen_agent.py --resume <task-id>
```

For voice input, point `--vosk-model` or `VOSK_MODEL_PATH` to an extracted model that matches the spoken language. Vosk processes the audio locally and passes the transcript to Screen Agent. In screenshot-only mode, Clicky captures five frames in memory and sends the last one; no image file is written by default. Screen Agent also supports `--interactive`, `--max-side` to downscale model inputs, and `--annotate` to mark the returned coordinates. PyAutoGUI's corner fail-safe remains enabled during live execution.

Use `--planner-model`, `--executor-model` (alias `--model`), `--planner-input`, `--max-tokens`, and `--transport` to override routing. An explicit executor without a configured planner selects a single model for new tasks. `--single-model` also applies on resume. New tasks honor `LM_STUDIO_MODEL` and `LM_STUDIO_PLANNER_MODEL`. Checkpoints save the selected models, input mode, transport, and token budgets. Explicit flags override the saved routing, and `--base-url` can point a resumed task at a moved endpoint. `LM_STUDIO_URL`, `LM_STUDIO_API_KEY`, and `LM_STUDIO_TRANSPORT` configure the connection.

## Controlled VS Code to Chrome workflow

This workflow writes a small JavaScript counter through the VS Code editor API, serves the verified file on loopback, and tests the counter in an isolated headless Chrome session. Install desktop VS Code (with `code` on PATH), Google Chrome, and the workflow's Python dependency.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-workflow.txt
.\.venv\Scripts\python.exe screen_agent.py --workflow vscode-browser --workflow-models --stop-after editor
.\.venv\Scripts\python.exe screen_agent.py --task-status <id>
.\.venv\Scripts\python.exe screen_agent.py --resume <id>
```

With `--workflow-models`, Mellum provides a text plan and UI-TARS proposes Chrome clicks from fresh screenshots. The fixed workflow owns the program and allowed controls. It checks proposed coordinates against the expected DOM element before dispatch and checks the score after each click. A rejected point can use the expected control's browser locator. Omit `--workflow-models` to run with fixed locators.

The disposable project, VS Code profile and logs live under `tasks/workflows`. SQLite records the editor save, browser load, counter observations and verification. Resume skips an established editor save. Failed browser verification can run again in a fresh browser instance. Changed files are preserved and left unverified. An interrupted editor write without matching file evidence is not replayed.


## Model-authored local web apps

Use a named browser oracle and describe the app in plain language. The authoring model writes the actual HTML and JavaScript. The runner saves that source through the isolated VS Code profile and runs it in a fresh Chrome context, with inline script, a restrictive sandbox policy and loopback-only browser routing. Output is one static HTML file. The browser inputs and assertions come from the oracle, not the model.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-workflow.txt
.\.venv\Scripts\python.exe screen_agent.py --workflow author-web-app --app-case temperature "Build a Celsius-to-Fahrenheit converter. Label the numeric input Celsius, provide Convert and Reset buttons, and use a single output with the converted number followed by F. Use the standard formula for arbitrary integers and decimals. Reset clears both input and output."
.\.venv\Scripts\python.exe screen_agent.py --workflow author-web-app --app-case filter --planner-model qwen/qwen3-vl-4b --max-tokens 2048 "Build a fruit filter. The text input must have id searchInput and its visible label must use for=searchInput. Use a button labeled Clear. Show an unordered list immediately, in this order: Apple, Apricot, Banana, Blueberry. When the Search input changes, show the items containing the query, ignoring case. Clear empties Search and restores all four items in order."
```

The verifier's inputs and expected results are kept separate from the first authoring prompt. A rejected source or browser assertion can trigger one repair from the failure message. Each attempted app gets its own folder. Use `--task-status <id>` to inspect the saved source, browser checks and failure details. `--resume <id>` checks the persisted artifact and avoids repeating an ambiguous editor write. This feature supports the two named oracles and the local WebSocket transport.


## Architecture

```mermaid
flowchart LR
    User[Typed instruction or Vosk transcript] --> CLI[Screen Agent CLI]
    CLI --> Read[Read-only screenshot analysis]
    CLI --> Runner[Persistent task runner]
    Read --> Models[LM Studio]
    Read --> JSON[JSON for Second Cursor]
    Runner --> Planner[Mellum plans and replans from text]
    Runner --> Executor[UI-TARS proposes actions and checks frames]
    Planner --> Models
    Executor --> Models
    Runner --> Journal[(SQLite checkpoints and events)]
    Runner --> Verify[Windows UI Automation checks]
    Verify --> Input[PyAutoGUI dispatch]
    Input --> Runner
```

1. The CLI chooses screenshot analysis or live execution. Read-only requests accept a capture or an image file and return an answer with suggested actions.
2. Live tasks keep the original goal, active step, recent verified progress, and pending receipts in each request. Mellum handles planning and replanning with a 4,096-token budget. UI-TARS sees screenshots during action and verification turns and has a 2,048-token budget. The runner assigns plan revision IDs and replaces only unfinished steps on a replan.
3. Before dispatch, the runner checks that the observation is current. It records each action's receipt around dispatch and uses a fresh observation to reconcile the effect. On resume it checks ambiguous in-flight input before any further action.
4. For supported goals, Windows UI Automation checks the actual control state in the initial foreground window. Opening a panel requires a visible matching container. Enabling or disabling requires an exact control with a binary Toggle state. Protecting a control requires a unique match and dispatch history. Before a click, the runner checks the target's bounds and the control under the proposed point. When safe, it can recover an invalid proposal with one click at an independently confirmed control center.
5. Unsupported goal grammar, an unavailable or ambiguous provider, or a change in window scope can leave the task unverified. Screenshot-only evidence cannot certify live completion. Exit codes are `0` for verified completion, `2` for paused or unverified, `1` for errors, and `130` for interruption.

| Location | Responsibility |
| --- | --- |
| `screen_agent.py`, `clicky.py` | Command-line entry points, including the existing VS Code launch target |
| `bappu/cli.py`, `bappu/clicky.py`, `bappu/config.py` | Command handling, voice input, model defaults, and workspace paths |
| `bappu/agent.py`, `bappu/lmstudio_http.py`, `bappu/lmstudio_socket.py` | Model routing, request assembly, and HTTP/WebSocket transport |
| `bappu/prompts.py`, `bappu/desktop_protocol.py`, `bappu/responses.py`, `bappu/types.py` | Phase instructions, WebSocket response schemas, parsing, and shared data types |
| `bappu/imaging.py`, `bappu/coordinates.py`, `bappu/actions.py` | Screenshot capture and annotation, coordinate conversion, and input dispatch |
| `bappu/task_runner.py`, `bappu/guarded_task.py` | Task loop, SQLite checkpoints, input reconciliation, and guarded dispatch |
| `bappu/control_verifier.py`, `bappu/windows_controls.py` | Goal predicates, control identity and hit testing, and Windows UI Automation access |
| `tests/` | Self-contained simulated desktop and automated regressions |
| `second-cursor/` | Browser demo of screenshot action JSON |

Live tasks allow up to 11 model calls per run, 10 actions per batch, and 50 attempted actions per task. A model can request up to three frames spaced 0.6 seconds apart. Journal data lives in `tasks/desktop.sqlite3`. Captured and submitted images remain in memory by default. SQLite records frame IDs, hashes, geometry, and task evidence rather than image bytes or file paths. Local task journals can still contain sensitive goals, actions and model text; keep them private.

### Reading the source

Follow a typed instruction such as "Open Accessibility settings, then enable Large Text." through these functions in order.

| Step | Open this file | What to follow |
| --- | --- | --- |
| 1. Choose a mode | [Clicky](bappu/clicky.py) -> [CLI](bappu/cli.py) | `run_instruction` forwards a typed or transcribed goal. In `main`, follow `--execute` to `_run_live_task`. That function connects capture, model analysis, Windows control inspection, and input dispatch. Screen Q&A takes the shorter `_run_once` path. |
| 2. Start a round | [Task runner](bappu/task_runner.py) | Start at `run_task` for locking and checkpoint creation or resume. Then read `_run` from the top. It chooses a phase, captures frames, asks for a proposal, and records the observation before evaluating it. |
| 3. Understand a point | [Model adapter](bappu/agent.py) -> [reply parser](bappu/responses.py) -> [coordinate conversion](bappu/coordinates.py) | `ScreenAgent.analyze` selects the model and prepares its input. For a click, follow `actions[].coordinates` through `parse_response`: submitted-image units become capture pixels, then the monitor origin gives desktop pixels. |
| 4. Decide whether to act | [Goal checks](bappu/control_verifier.py) -> [guarded turn](bappu/guarded_task.py) | For this example, `parse_goal` recognizes a visible panel and a toggle. `controlled_turn` reads their state and checks a proposed click against the live control. Free-form goals take the screenshot path in `_run`; follow `_dispatch_model_batch` for freshness and click checks. |
| 5. Follow the effect | [Input](bappu/actions.py) -> [task journal](bappu/task_runner.py) | `execute_actions` surrounds each input with receipts. An `observation` records what the model proposed, `action_dispatched` records an input call, and `goal_verified` records independent control evidence. On resume, the runner uses the pending receipts to decide what still needs checking. |

For the separate editor/browser workflows, follow `_run_vscode_workflow` or `_run_authoring_workflow` in the [CLI](bappu/cli.py) into [the fixed counter workflow](bappu/vscode_workflow.py) or [model-authored pages](bappu/web_authoring.py). To inspect the desktop loop without operating Windows, read the [simulated desktop](tests/desktop_fixture.py) alongside the [control-verification tests](tests/test_control_verifier.py).

### Action format

| Action | Required arguments |
| --- | --- |
| `click`, `double_click`, `right_click`, `move` | `coordinates` for the visible target |
| `drag` | `coordinates` and `end_coordinates` for a left-button drag |
| `type` | `text` for the focused control |
| `press` | One key in `keys`, such as `["enter"]` |
| `hotkey` | Two to four distinct key names in `keys`, modifiers first |
| `scroll` | `coordinates`, `direction` (up/down/left/right), and integer `amount` from 1 to 10 |

Model action points are integer `{"x": x, "y": y}` pairs on the newest frame. Live UI-TARS 1.5 uses pixels in the submitted image by default. Other requests default to normalized 0–1000 model coordinates. Use `--coord-mode` to override this. The response converts points to capture-local and desktop pixels, accounting for resized frames and monitor offsets. The executor validates the full batch before dispatch.

To preview actions in the browser, run `npm.cmd ci` and `npm.cmd run dev` in `second-cursor/`, open the displayed URL, and paste the screenshot response JSON or an action array into **Action JSON**.

## Screenshot privacy and optional diagnostics

Screen capture, resize, native UI-Mate history and the overlay screenshot option use image bytes in memory. Image files are not saved by default. The model request still contains the image when screenshot analysis is requested. Bappu does not control LM Studio's own logging, history, buffering or other configured server retention. The native HTTP and compatible structured requests ask the server not to store responses. Task journals contain frame identifiers, hashes, geometry plus task/model text and action receipts, not raw screenshot files or screenshot paths. Keep journals private.

Explicitly opt in with `--debug-save-screenshots` only when you need local model-input images for debugging. `--annotate <output.png>` is also an explicit request to save an annotated copy. These optional files can contain private desktop contents; keep them local and remove them yourself when no longer needed. Historical local diagnostics are not deleted by an update. Local benchmarks and raw evidence are not included in the public repository.

## Tests

Run the self-contained offline unit suite (no LM Studio inference or real desktop mouse/keyboard input required):

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## Experimental routes

The native UI-Mate adapter and strict shared communication contract are selectable; existing defaults are unchanged. Start with a read-only screenshot proposal before testing live control.

```powershell
.\.venv\Scripts\python.exe screen_agent.py --native-ui-mate "Inspect the visible controls"
.\.venv\Scripts\python.exe screen_agent.py --native-ui-mate --native-fallback --execute "Open Preferences"
.\.venv\Scripts\python.exe screen_agent.py --strict-contract --execute --planner-model tencent_ui-mate-9b --executor-model qwen/qwen3-vl-4b --planner-input vision --transport websocket --max-tokens 4096 "Open Preferences"
```

Native live mode requires explicit approval per action batch, a fresh screenshot and independent UI Automation click checks. Fallback is offered only before any native dispatch, not after an uncertain effect. Strict live shared mode limits proposals to one action before a fresh observation. Both experimental routes can pause rather than make unsafe or unverified claims. Arbitrary long-horizon tasks are not guaranteed to complete.

## Experimental hybrid desktop execution (benchmark before rollout)

The existing routing and execution defaults are unchanged. Run the same local
Qwen3-VL-4B model in both arms, with LM Studio at its default loopback endpoint:

```powershell
# Baseline (strict, one action per round)
.\.venv\Scripts\python.exe screen_agent.py --execute --strict-contract --single-model --executor-model qwen/qwen3-vl-4b "Open Accessibility settings"

# Hybrid
.\.venv\Scripts\python.exe screen_agent.py --execute --hybrid --single-model --executor-model qwen/qwen3-vl-4b "Open Accessibility settings"

# Optional separate experiment: guarded native UIA Invoke/Toggle
.\.venv\Scripts\python.exe screen_agent.py --execute --hybrid --native-patterns --single-model --executor-model qwen/qwen3-vl-4b "Open Accessibility settings"
```

Use controls that actually exist in the test window. Hybrid mode adds:

- Up to 24 observation-local UIA targets with opaque IDs. The model can select an
  ID instead of estimating coordinates. Ambiguous, disabled and off-monitor
  targets are omitted. Exact label and live hit validation remain in place.
- A single click can survive unrelated repaint only when UIA scope, identity,
  state, bounds, pixels inside its target rectangle and live hit are unchanged.
  Other input retains exact-frame freshness and stable UIA focus. An explicitly
  authorized workspace-file editor may tolerate at most 128 altered pixels only
  when independent document identity, content, selection and foreground scope
  all remain unchanged. Unsupported or ambiguous states still pause.
- Exact independent goal predicates for `Set field "Name" to "Ada"` and
  `Create file "C:\\path\\out.txt" containing "hello"`. The latter checks exact UTF-8
  bytes in a local regular file; neither predicate writes anything. Passwords,
  unreadable values, ambiguous names and unsupported phrasing are not verified.
  Existing guarded toggle/visible/protected checks remain in place. A matching
  final state proves that state, not that a new side effect necessarily occurred.
- An explicit trusted local workspace route adds exact folder/file milestones,
  real disk checks, and a scoped editor text and reopen verification. This
  experimental route requires programmatic workspace authorization; it does not
  automatically authorize arbitrary files or claim that a partial result is done.
- A cancellable deadline for local LM Studio WebSocket predictions prevents
  stalled requests from blocking indefinitely, without silently retrying them.
- Compact context, bounded semantic observation retries, and no model-authorized
  repeat of a dispatched batch with uncertain outcome. Unsupported goals remain
  unverified rather than equating a model claim with success.
- Native patterns are separately opt-in, limited to exact guarded invokers and
  readable binary toggles. A failed or ambiguous native dispatch is never followed
  automatically by a mouse click. The actual Windows COM path needs live testing.

No new external model provider, paid service dependency, screenshot persistence
or benchmark output directory. The existing local journal contains action and
goal text; do not use sensitive production files or accounts for testing.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m unittest tests.test_hybrid_execution -v
```

The paired simulated repaint test uses identical task and policy: the baseline
pauses on a stale frame; the hybrid arm completes with one intended click.
Native tests simulate both success and ambiguous failure. These are regression
tests, not estimates of real model accuracy or Windows UIA reliability.

Next, test both arms on identically reset Windows fixtures using the same local
model, transport, image resolution, token budget, and action/round limits. Record
independent task success, unsafe or duplicate actions, false completion, latency,
model calls, tokens and intervention. Run at least three repeats on each of
20 varied tasks (settings, Notepad, File Explorer, browser, multi-step tasks),
including distractor controls, overlay, scope changes, delayed effects and interruption.
Keep only aggregate metrics; no screenshots or raw benchmark dumps in Git.
Require no safety regressions and improved independent success before enabling
hybrid by default. Test native patterns as a third arm. Consider LangGraph only
after measuring remaining orchestration failures.

The new implementation is original Python built around the existing Bappu
runner. Architectural inspiration: Microsoft UFO (UIA/visual targeting), Agent S
(grounding/reflection), OpenAdapt (structured desktop observations) and OSWorld
(independent task outcome evaluation). No upstream source files were copied.


## Experimental LangGraph orchestration (feature branch only)

Install the optional local package, then load both model IDs in LM Studio. The
default pair is UI-Mate 9B for planning/recovery and Qwen3-VL-4B for visual
grounding and verification. Override either ID explicitly. This option is
restricted to local loopback, with no LangSmith tracing or screenshot output.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-langgraph.txt
.\.venv\Scripts\python.exe screen_agent.py --execute --langgraph --planner-model tencent_ui-mate-9b --executor-model qwen/qwen3-vl-4b --transport websocket "Open Accessibility settings"
# Or use spoken input with clicky.py --execute --langgraph --voice and a local Vosk model.
# Inspect or resume a stopped run with the existing commands (no mode switch):
.\.venv\Scripts\python.exe screen_agent.py --task-status TASK_ID
.\.venv\Scripts\python.exe screen_agent.py --resume TASK_ID
```

The state graph runs **observe → planner / visual grounder / verifier →
validate → guarded dispatch or state transition → observe**. A separate
recovery edge can request a new remaining plan only after repeated independent
no-progress evidence, with at most two replan requests. It never replays an
ambiguous or pending action. The graph and legacy driver share the same
observation, action validation, durable dispatch receipts, independent
verification and model transport code, rather than duplicating the safety loop.

Graph state contains only routing/checkpoint metadata and receipt status.
The existing SQLite journal is the authoritative durable state; resume
reconstructs from that journal with a new observation, not from stale graph
screenshots or an automatically replayed side-effect node. One serialized
runtime owns the UI Automation COM context and desktop actions. An unexpected
foreground change pauses before another screenshot/model request or dispatch.
The only automatic window transition exception is an independently verified,
explicitly authorized workspace file-open/return. Other cross-app transitions
currently require restoring the original task window; they are not silently
approved. A model completion claim remains insufficient for independent success.

Offline graph tests use generated fixtures only:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_langgraph_orchestration -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

This feature has not yet been validated on live desktop/GPU workloads. Compare
it against the legacy hybrid driver using the **same** planner/grounder models,
settings, task fixtures, and limits. A graph library alone does not establish
better planning or faster execution. Only merge after independently verified
task success, recovery, latency and safety metrics justify the change.

Official graph API: https://docs.langchain.com/oss/python/langgraph/use-graph-api


## Experimental guarded local note tools

For supported local file tasks, screenshots and simulated clicks are not
necessary. The separate opt-in note tool route uses a local Qwen model to
produce a compact typed create-only plan, validates exact requested folder,
file and content, writes through ordinary exclusive filesystem operations,
checks the saved bytes independently, then opens that exact file in real
Windows Notepad. A new selected matching tab and independently read editor
text must agree with disk before success is reported. No screenshots, shell
commands, overwrites, linked/reparse paths, or remote services are used.

Create only an empty, explicitly authorized direct child of Windows TEMP
as the workspace boundary. The model creates requested children itself.
For example:

```powershell
$workspace = Join-Path $env:TEMP ("BappuNote_" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $workspace | Out-Null
.\.venv\Scripts\python.exe screen_agent.py --execute --local-tools --workspace-root $workspace --planner-model qwen/qwen3-vl-4b 'Create a folder named Notes and save a text file named Handover.txt with the title "Handover" and three tasks: Review, Fix, and Test. Reopen the file in Notepad and verify the tasks. Tell me where it was saved.'
```

The local capability has deliberately narrow semantics: named folder and
ordinary .txt file, quoted title, explicit task list, create/save/reopen.
Unsupported mixed requests or unsafe paths are rejected before writing.
If the user is actively using the desktop, the file can be saved but Notepad
verification pauses; the result is partial, not a success claim. Existing
same-name tabs are never read. The model selects content and paths, while
independent verification is derived from the authorized user request.

This is a distinct capability path, not an improvement attributed to
LangGraph or the earlier vision-only desktop benchmark. Use it for file
operations that can be safely and deterministically executed; the visual
runner remains available for tasks requiring general GUI interaction.


## Experimental local read-only web research

A separate research path lets the local text-capable model plan short search
queries, select retrieved source IDs, extract public evidence, and compare
verified offers. No normal browser profile, screenshots, checkout, sign-in,
payments, or arbitrary model-generated URLs are involved.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-mcp.txt
.\.venv\Scripts\python.exe screen_agent.py --web-research --research-provider chrome-retailers --planner-model qwen/qwen3-vl-4b "Find smartphones in India with at least 16 GB of physical RAM and 256 GB of internal storage. Compare current retailer prices and availability. Do not place an order."
```

The narrow smartphone comparison route requires explicit India physical RAM
and internal storage thresholds. It accepts only exact retrieved direct
product links from known reputable retailers, independently checks quoted
physical RAM, storage and price in the same offer, and excludes virtual RAM,
conditional effective prices or unsupported claims. Missing discount,
warranty, stock and delivery evidence is marked unknown. A best-value
comparison requires three independently verified distinct model offers.

Provider selection is explicit. For browser-only research use `--research-provider chrome`:
local Chrome via Playwright, in a fresh non-persistent headless profile (add
`--browser-visible` to watch), reads Google
and independent first-party retailer search pages, then exact observed product links.
No search API, purchase, sign-in, screenshot persistence, or verification bypass.
A blocked site is not retried; unverified offer evidence never becomes a recommendation.
Use `--research-provider chrome-retailers` to select only Amazon India and Flipkart
first-party browse pages, without any Google search or Croma access.
The default uses Tavily's documented free
rate-limited keyless MCP; it respects a bounded Retry-After and stops if the
limit persists. Alternatively select `--research-provider firecrawl` for
Firecrawl's separately documented anonymous Search MCP; direct product pages
are then read with the existing local public web MCP, which stops on blocks.
Neither route signs up, pays, rotates identity, solves human verification,
or silently switches provider. If a provider denies anonymous access, the
application reports a blocked/partial result rather than inventing offers.

Official docs:
- https://docs.tavily.com/documentation/keyless
- https://docs.firecrawl.dev/mcp-server/keyless
- https://docs.firecrawl.dev/rate-limits

The Chrome route has retrieved live retailer pages and verified individual
offers, but a complete three-alternative recommendation remains unvalidated.
Unit tests use offline evidence fixtures only.


## General natural-language agent (React and terminal)

The floating Electron overlay has one natural-language input. The local model
chooses an appropriate capability automatically: chat, current screen question,
visible Chrome browsing, create-only local workspace or guarded desktop agent.
There is no task or provider selector. Start the overlay with
`npm.cmd run desktop` from `second-cursor`. The terminal uses the same shared
dispatcher:

```powershell
.\.venv\Scripts\python.exe screen_agent.py --agent "Find information about paracetamol and where it is sold"
.\.venv\Scripts\python.exe screen_agent.py --agent "Explain binary search"
```

The general Chrome agent iteratively searches, opens observed links, reads
pages, uses ordinary visible site-search fields, navigates safe browsing
buttons, scrolls and checks source quotes. It opens an isolated Chrome window,
not the user's signed-in profile. No search API is used. It resolves likely spelling errors separately from site planning, can search model-selected legitimate first-party sites through actual visible search fields, and rejects empty search shells. It stops at access
challenges, never purchases, enters credentials or submits orders. Evidence is
limited to observed pages, and unverified results are labeled.

The general desktop route proposes approval for the requested scope before
using exact registered Windows application launch and independently verified native UI Automation where applicable, otherwise the existing guarded hybrid/LangGraph runner and screen observation. It pauses at consequential or ambiguous actions instead of
executing them. `--agent --approve` is the terminal equivalent of approving a
routine scoped action. Supported create-only note requests use a disposable
TEMP workspace; other requests may be attempted with the guarded desktop agent.
Broad destructive, financial, credential or external communication actions
are not silently performed. Progress and cooperative cancellation are shown in
the overlay. Explicit specialist flags remain for benchmark comparison.


## Composite task orchestration

The same single natural-language input can now request several capabilities
in one task. A local model selects the ordered high-level tools; a deterministic
compiler binds the original user clauses, explicit app names, arithmetic
operands, artifact names and typed dependencies. The complete scoped plan is
shown for approval before any local side effects. The overlay retains that
exact approved plan rather than asking the model to generate a new one.

Currently supported composite stages are public browser evidence, registered
Windows app launch, bounded explicit arithmetic through actual Calculator
UI Automation buttons, independently recognized native desktop control state,
and create-only text notes in a new disposable TEMP child. A note is rendered
only from verified earlier source quotes/URLs or independently observed numeric
receipts, not model-written guessed content. It is read back from disk and
reopened in actual Notepad for independent verification. Unverified stages
block dependent actions. A limited planning/quote-selection repair may run
before dispatch; ambiguous effects are not replayed. Cancel retains completed
receipts and created files.

Example terminal entry point remains:

```powershell
.\.venv\Scripts\python.exe screen_agent.py --agent "Open Calculator and calculate 12 multiplied by 8. Show History. Create a folder named Demo inside Windows temporary folder and a file named Result.txt with the observed result. Reopen it and verify."
```

The overlay presents a scoped approval button; terminal execution requires
`--approve`. General arbitrary cross-app actions, multiple calculations or
unstructured filesystem operations remain limited by the available capabilities
and verification. Consequential actions are not automatically performed.
