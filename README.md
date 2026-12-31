# Bappu AI

Bappu AI is a local-first Windows assistant that turns a natural-language request into a useful answer or a scoped sequence of actions. Type or speak into the floating React/Electron assistant, or use the same agent from the terminal. The model chooses the appropriate capability; you do not choose a task mode or search provider.

Instead of forcing every operation through screenshot clicks, Bappu uses public Chrome browsing, native Windows UI Automation (UIA), safe local file tools and independently verified results whenever available. A visual desktop agent is available for tasks requiring more general interaction. This is an experimental assistant, not a guarantee of arbitrary desktop automation.

## Getting started

### Prerequisites

- Windows (Windows 11 tested; native app verification depends on available UIA providers), Python 3.10 or newer, and a supported Node.js LTS release with npm.
- [LM Studio](https://lmstudio.ai/) running locally. Load **Qwen3-VL-4B** (model ID `qwen/qwen3-vl-4b`) for the main agent. For the guarded visual desktop fallback, also load **Tencent UI-Mate 9B** (ID `tencent_ui-mate-9b`).
- Installed Google Chrome for browser tasks, Windows Calculator and Notepad for the demonstrated native and file workflows.
- For voice input only, download an extracted English speech model such as [Vosk small en-us 0.15](https://alphacephei.com/vosk/models). No cloud speech API is required.

Start LM Studio's local server on port 1234, with a model loaded. A practical tested configuration is an 8,192-token context per model; on a 16 GB GPU, quantized model builds are recommended. Actual latency and memory requirements depend on model, context and GPU.

From the repository root in PowerShell:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-mcp.txt -r requirements-websocket.txt -r requirements-langgraph.txt
.\.venv\Scripts\python.exe screen_agent.py --models
cd second-cursor
npm.cmd ci
npm.cmd run desktop
```

The desktop command builds React and opens the floating Electron window. For an existing build, use `npm.cmd run desktop:launch` inside `second-cursor`. The Electron bridge expects the Python environment at the repository root's `.venv`.

### Use the floating assistant

- Click the microphone to record one instruction with local Vosk. Recording stops when an utterance is recognized or after 15 seconds. Nothing is recorded until you click.
- Use the small expand arrow to type without recording. Select an available model if needed; the default favors Qwen3-VL-4B. Press Submit and read the result below the input.
- Ask naturally. The assistant selects chat, screen reading, browser browsing, workspace tools, native app interaction or a guarded desktop route. Composite requests can use several of these in one task.
- Review the proposed scope or ordered plan when prompted. Approve only the operations you intend to authorize.
- Progress and independently verified stage results appear in the panel. Drag the window by its header or minimize it when not needed.
- Cancel stops voice recording or requests a task stop at the next safe checkpoint. During foreground work the overlay may hide; use **Ctrl+Shift+F12** to request cancellation. An in-flight model request may need time to return. Completed, verified writes are not rolled back.

For voice, place the extracted model at `models/vosk-model-small-en-us-0.15` relative to the project root, or set the environment variable before launching the overlay:

```powershell
$env:VOSK_MODEL_PATH = 'C:\path\to\extracted-vosk-model'
```

### Use the terminal

From the repository root, the CLI uses the same automatic task dispatcher as the overlay:

```powershell
.\.venv\Scripts\python.exe screen_agent.py --agent "Explain binary search"
.\.venv\Scripts\python.exe screen_agent.py --agent "Find information about paracetamol and where it is sold"
.\.venv\Scripts\python.exe screen_agent.py --agent "Open Calculator and show History"
```

For local actions, the unapproved command returns the suggested scope instead of executing it. After reviewing that scope, run the requested goal with `--approve` to authorize routine scoped effects:

```powershell
.\.venv\Scripts\python.exe screen_agent.py --agent --approve "Open Calculator and calculate 12 multiplied by 8. Show History. Create a folder named Demo inside Windows temporary folder and a file named Result.txt with the observed result. Reopen it and verify."
```

Unlike the overlay's frozen approved-plan token, submitting a fresh CLI invocation creates a new planning request; `--approve` authorizes the goal's scoped local actions, not an arbitrary command. The CLI prints JSON with completion or partial status. The default local endpoint is `http://localhost:1234/api/v1`; use `--base-url` or `LM_STUDIO_URL` for a compatible local endpoint, and `--model` or `LM_STUDIO_MODEL` for the primary model. The general agent's guarded visual fallback requires the two specific model IDs above.

## How Bappu works

```mermaid
flowchart TD
    Input[React input or local voice] --> Bridge[Electron limited IPC and Python bridge]
    Terminal[CLI --agent] --> Dispatcher[Shared task dispatcher]
    Bridge --> Dispatcher
    Dispatcher --> Router[Local model: choose capability or composite plan]
    Router --> Approval[Scope and approval for local effects]
    Approval --> Stages[Validated typed stages and dependencies]
    Router --> Read[Chat and screen questions]
    Router --> Browse[Public Chrome browsing]
    Stages --> Browse
    Stages --> Native[Registered apps and native UIA]
    Stages --> Files[Create-only local file tools]
    Stages --> Guarded[Guarded visual desktop agent]
    Browse --> Verify[Independent evidence and typed receipts]
    Native --> Verify
    Files --> Verify
    Guarded --> Verify
    Verify --> Stages
    Verify --> Result[Progress, verified results or honest partial status]
    Read --> Result
```

- **Automatic routing:** the local model selects capabilities from the instruction. Chrome uses a fresh isolated browser instance, ordinary public site navigation, observed links and searchable fields, and actual page quotes. It does not require an external search API or the user's signed-in profile.
- **Composite orchestration:** the model proposes ordered high-level stages; deterministic validation binds them to the original user clauses, registered apps, supported arithmetic, requested artifact names and explicit dependencies. The overlay freezes the approved plan.
- **Independent receipts:** a browser stage must provide an actual observed source quote and URL; arithmetic is compared against Calculator's real UIA result; a control stage must prove the requested state; a note receives verified prior receipts rather than facts invented by the model. Files are read back from disk and reopened in actual Notepad to check the exact editor contents.
- **Guarded execution:** where a direct capability is unsuitable, the existing strict hybrid/LangGraph desktop runner observes the screen and UIA state, validates target identity and coordinates, dispatches bounded actions, then independently checks what changed. It pauses on ambiguous targets, stale observations, unexpected foreground changes and unsafe commands.
- **Failure handling:** bounded repair can correct planning or source-evidence problems before dispatch. A failed stage blocks dependent effects. Ambiguous dispatched actions are not blindly replayed. Partial receipts remain available, including any files already created.

### Example workflows and observed results

These examples were tested on a real Windows desktop using the local Qwen3-VL-4B model and the single-input Electron overlay. The timings are individual observed runs, not throughput guarantees or a general success-rate benchmark.

| Natural-language workflow | Observed verification | Time |
| --- | --- | ---: |
| Find the latest Python release on the official Python website, save the observed release and source in a new TEMP text note, reopen and verify it | Actual public source quote and URL in exact saved file; actual Notepad contents verified | 25.6 s |
| Open Calculator, calculate 137 multiplied by 29, show History, save the result in a new TEMP note and reopen it | Real display value 3973, History pane verified, exact saved note reopened | 14.6 s |
| Open Calculator and show History | Registered app foreground and native History pane independently verified | 9.7 s |

A normal browser lookup can also provide links to reputable public information or pharmacy product listings. A listing is not proof of current stock, price or local delivery availability. Bappu stops at human-verification and access challenges rather than bypassing them.

### Current boundaries

The composite capabilities currently support public browser evidence, registered app launch, one bounded explicit arithmetic calculation through native Calculator controls, independently recognizable control state, and new text notes in a disposable Windows TEMP workspace. Arbitrary multi-app workflows, arbitrary filenames/paths, multiple arithmetic operations, complex spreadsheets and unstructured editing are not guaranteed. Other desktop goals may attempt guarded visual control but remain unverified if their outcome cannot be independently observed.

Bappu does not silently purchase, pay, submit orders, enter credentials, delete existing files, send messages or perform other consequential actions. Local note tools are create-only, reject traversal and links/reparse paths, and do not overwrite existing files. Approval is scoped, not unrestricted shell access. Browser authentication, checkout and verification challenges stop the browsing route.

## Project structure

| Location | Responsibility |
| --- | --- |
| `second-cursor/src/App.tsx`, `second-cursor/electron/` | Floating React UI, limited Electron IPC, progress and cooperative cancellation |
| `bappu/overlay_bridge.py`, `bappu/cli.py` | UI/terminal input, local speech capture and shared dispatcher entry points |
| `bappu/task_dispatcher.py`, `bappu/composite.py` | Automatic tool routing, typed plan validation, dependencies and stage receipts |
| `bappu/browser_agent.py` | Public Chrome navigation and observed source evidence |
| `bappu/desktop_service.py`, `bappu/calculator_service.py` | Exact registered app launch, native controls and verified Calculator operations |
| `bappu/local_workspace_tools.py`, `bappu/notepad_verifier.py` | Scoped create-only files, disk checks and real Notepad verification |
| `bappu/agent.py`, `bappu/lmstudio_http.py`, `bappu/lmstudio_socket.py` | Model requests, structured outputs and local LM Studio transport |
| `bappu/task_runner.py`, `bappu/graph_orchestrator.py`, `bappu/guarded_task.py` | Stateful guarded desktop execution, graph routing and checkpoints |
| `bappu/windows_controls.py`, `bappu/control_verifier.py`, `bappu/coordinates.py`, `bappu/actions.py` | UIA state, independent goal verification, coordinate mapping and input dispatch |
| `tests/` | Self-contained offline regression tests |

## Privacy and safety

The general agent runs on local LM Studio and requires no paid model or search API. Public browser tasks send normal network requests to websites. The renderer has no Node access, arbitrary process execution or direct shell control.

Screenshot capture, resizing and native UI-Mate image history remain in memory by default. When a screenshot is needed, it is sent to the configured local model. Bappu asks compatible APIs not to store responses, but cannot control LM Studio's own logging, buffering or retention settings. Task journals may contain goals, actions, frame IDs/hashes and model text, not screenshot bytes or saved screenshot paths. Keep local journals and personal data private.

Only explicit debugging options such as `--debug-save-screenshots` or `--annotate <output.png>` write images. Historical diagnostics are not removed automatically. Raw benchmarks and local screenshot evidence are excluded from the public repo.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| No models in the overlay | Start LM Studio's local server, load Qwen3-VL-4B, and run `screen_agent.py --models` using the virtual environment. |
| Desktop bridge missing Python | Create the repository-root `.venv` and install requirements above. |
| No microphone transcript | Verify the extracted Vosk model location, Windows microphone permissions and input device. Set `VOSK_MODEL_PATH` before launching Electron. |
| Chrome cannot search or show a page | Verify Chrome is installed and the site is accessible. Bappu may stop on human verification, blocked pages or lack of source evidence. It does not bypass access controls. |
| Desktop task pauses | Review the reason, ensure both visual fallback models are loaded, and keep the approved target window in focus. Avoid using the mouse/keyboard while Bappu is operating it. |
| Slow inference | Try a quantized model and shorter context/output budget for explicit specialist routes. Check GPU memory and avoid running concurrent model workloads. |
| Task only partially completed | Review the verified receipts and paths. Missing evidence or an ambiguous action is not success; do not assume it is safe to repeat a write. |

## Developer commands and optional specialist routes

Most users should start with `--agent`. The following explicit routes remain available for development and controlled tests. They are not dropdowns in the overlay.

```powershell
# Offline regressions (no real mouse/keyboard dispatch or model inference).
.\.venv\Scripts\python.exe -m unittest discover -s tests -v

# CLI help and screenshot-only questions.
.\.venv\Scripts\python.exe screen_agent.py --help
.\.venv\Scripts\python.exe screen_agent.py --compact "Read the visible dialog"

# Guarded hybrid / native UIA experiment.
.\.venv\Scripts\python.exe screen_agent.py --execute --hybrid --native-patterns --single-model --executor-model qwen/qwen3-vl-4b "Open Accessibility settings"

# Explicit LangGraph route (experimental, requires both local models).
.\.venv\Scripts\python.exe screen_agent.py --execute --langgraph --planner-model tencent_ui-mate-9b --executor-model qwen/qwen3-vl-4b --transport websocket "Open Accessibility settings"

# Inspect/resume a persistent desktop task using its printed ID.
.\.venv\Scripts\python.exe screen_agent.py --task-status TASK_ID
.\.venv\Scripts\python.exe screen_agent.py --resume TASK_ID

# React build, from second-cursor.
cd second-cursor
npm.cmd run build
```

The offline suite at the composite feature revision contains 166 tests: 165 passed, one Windows symlink-privilege-dependent test skipped. That is regression evidence, not an estimate of desktop success. The isolated LangGraph and legacy drivers share safety checks, persistent receipts and independent verification; graph orchestration alone has not been established as more accurate.

Additional optional development paths:

- `--native-ui-mate` and `--native-fallback`: use the native UI-Mate action adapter and offer explicit hybrid fallback only before an action has been dispatched.
- `--strict-contract`: compact shared structured communication and one action per fresh observation.
- `--local-tools --execute --workspace-root <empty TEMP child>`: explicitly scoped note creation, disk checking and Notepad reopen; use a new disposable empty directory and an explicit folder, file, title and task list.
- `--web-research --research-provider chrome-retailers`: separate narrow smartphone-offer comparison experiment; not the automatic general browser agent. Public-source evidence can be incomplete. Optional Tavily/Firecrawl provider routes have their own limits and are intentionally not required by the main agent.
- `--workflow vscode-browser` and `--workflow author-web-app --app-case temperature|filter`: isolated VS Code/browser developer experiments. Install `requirements-workflow.txt`; this path requires desktop VS Code with `code` on PATH and installed Chrome. The fixed counter uses independent DOM checks, and the model-authored app has an independent named oracle. Inspect or resume via task ID. These are constrained experiments, not arbitrary app-development capabilities.
- `clicky.py --voice`: original terminal Vosk entry point. Specify `--vosk-model` or `VOSK_MODEL_PATH`. `clicky.py --execute` is the explicit legacy desktop route.
- `npm.cmd run dev` from `second-cursor`: legacy browser-based Action JSON preview; use the Electron desktop command for the live assistant.

To inspect the guarded desktop loop, follow `run_task` and `_run` in [task_runner.py](bappu/task_runner.py), then [guarded_task.py](bappu/guarded_task.py), [control_verifier.py](bappu/control_verifier.py) and [actions.py](bappu/actions.py). Read [desktop_fixture.py](tests/desktop_fixture.py) for offline simulation examples.

The native and hybrid implementation is original Python built around Bappu's runner. Architectural inspiration includes Microsoft UFO, Agent S, OpenAdapt and OSWorld; their source files were not copied.
