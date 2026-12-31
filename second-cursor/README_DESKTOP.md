# Bappu floating desktop voice overlay

This is a separate Electron window built with the existing React/Vite project. It does not replace the Second Cursor demo.

## Launch

From the second-cursor directory in PowerShell:

```powershell
npm.cmd install
npm.cmd run desktop
```

For an existing build, `npm.cmd run desktop:launch` opens the floating window directly. The local Python environment must be available at the project root's `.venv` and LM Studio's local server should be running on port 1234 with a model loaded.

## Use

- Tap the floating microphone and speak one instruction. Speech recognition runs locally through Vosk; the recording ends with a recognized utterance or after 15 seconds. No microphone capture happens before the click.
- Tap the small arrow to expand the panel without recording, type a question, and press the send button.
- Select a loaded model. The default favors Qwen3-VL-4B when available.
- The answer appears below the input. The model name and elapsed time appear alongside the answer.
- Choose a task mode. Chat is the default read-only route; Ask about screen captures an in-memory screenshot and sends it only to local LM Studio. The overlay may appear in the screenshot.
- Chrome research uses the same experimental India smartphone research as CLI `--web-research --research-provider chrome-retailers`. The direct retailer option avoids Google; the broader option uses Google and retailers. Visible Chrome is optional. No orders, accounts, or verification bypasses. Partial results are not recommendations.
- Create note in TEMP uses the same guarded local tool pipeline as CLI `--execute --local-tools --workspace-root <path>`. Create an empty disposable direct child of Windows TEMP first, supply its absolute path, and check authorization. Only the supported named-folder/text-file/title/task-list/reopen story is allowed; it uses create-only paths and verifies the actual disk and Notepad contents.
- General visual desktop execution, hybrid, and LangGraph remain terminal-only until a scoped approval UI is implemented.
- Minimize or close the panel from its header. Cancel stops a local voice recording immediately; a running task cooperatively stops at its next safe checkpoint. A model request already in progress can take time to return. Completed file operations are retained and reported, not rolled back. The window shows progress and keeps the task busy until its final result.
- Drag the panel by its header.

The speech model is installed at `../models/vosk-model-small-en-us-0.15`. Set `VOSK_MODEL_PATH` to another extracted Vosk model directory if desired. The model is distributed by Alpha Cephei: https://alphacephei.com/vosk/models.

## Shared architecture

React or microphone -> Electron preload (limited IPC) -> Electron main -> Python overlay bridge -> typed task dispatcher -> local model or independently verified capability. The terminal uses the same dispatcher for these modes. Progress and cancellation use explicit JSON line messages over the isolated subprocess; the renderer never chooses a process command.

The renderer has no Node access or arbitrary process execution. Query bridge checks loopback endpoint and loaded model identifiers; no cloud API is called. Chat storage is disabled at the local API. Execution is opt-in and limited to the authorized create-only TEMP note capability; ordinary chat and screen questions never dispatch actions.

```powershell
# Python bridge regression tests, from Bappu root
.\.venv\Scripts\python.exe -B -m unittest tests.test_overlay_bridge
# Existing React build, from second-cursor
npm.cmd run build
```
