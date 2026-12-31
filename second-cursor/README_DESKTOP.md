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
- Ask naturally. Bappu selects chat, screen reading, visible Chrome tools, safe file tools or guarded desktop actions automatically. No task/provider selection.
- Chrome browsing uses the installed browser in an isolated session; public web searches and source reading are not limited to smartphones. It may navigate observed links, search a website, scroll or click safe browsing controls. It stops on verification, login, checkout or unsafe actions.
- If the request requires executing local actions, Bappu shows the proposed scope for approval. Approved routine actions may open an exactly registered app and operate on independently recognized native UI controls; other actions use the existing guarded desktop agent or create-only note capability; consequential actions stop for review.
- Minimize or close the panel from its header. Cancel stops a local voice recording immediately; a running task cooperatively stops at its next safe checkpoint. A model request already in progress can take time to return. Completed file operations are retained and reported, not rolled back. The window shows progress and keeps the task busy until its final result.
- Drag the panel by its header.

The speech model is installed at `../models/vosk-model-small-en-us-0.15`. Set `VOSK_MODEL_PATH` to another extracted Vosk model directory if desired. The model is distributed by Alpha Cephei: https://alphacephei.com/vosk/models.

## Shared architecture

React or microphone -> Electron preload (limited IPC) -> Electron main -> Python overlay bridge -> typed task dispatcher -> local model or independently verified capability. The terminal uses the same dispatcher for these modes. Progress and cancellation use explicit JSON line messages over the isolated subprocess; the renderer never chooses a process command.

The renderer has no Node access or arbitrary process execution. Query bridge checks loopback endpoint and loaded model identifiers; no cloud API is called. Chat storage is disabled at the local API. Execution is opt-in via the proposed scope, rather than a mode selection. General desktop uses the guarded hybrid/Graph runner. Sensitive or consequential actions still stop before dispatch.

```powershell
# Python bridge regression tests, from Bappu root
.\.venv\Scripts\python.exe -B -m unittest tests.test_overlay_bridge
# Existing React build, from second-cursor
npm.cmd run build
```


Composite requests can chain public browser evidence, registered app launch,
verified Calculator arithmetic, independently recognized control state, and a
new TEMP text note. Review the ordered plan once; subsequent stages receive
only verified typed receipts. The task stops before dependent work if evidence
is missing. Completion shows the stage-level source, display, control and
disk/Notepad verification evidence, not just the model's assertion. The
overlay hides while a local app needs foreground access and returns on finish.
Use Ctrl+Shift+F12 to request cancellation while the overlay is hidden.
