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
- "Include desktop screenshot" is opt-in, read-only, and sends the image only to local LM Studio. It may contain the opened overlay. No model actions are executed by this feature.
- Minimize or close the panel from its header. Cancel stops the local client/recording; inference already accepted by LM Studio may take longer to stop.
- Drag the panel by its header.

The speech model is installed at `../models/vosk-model-small-en-us-0.15`. Set `VOSK_MODEL_PATH` to another extracted Vosk model directory if desired. The model is distributed by Alpha Cephei: https://alphacephei.com/vosk/models.

## MVP architecture

React -> Electron preload (limited IPC methods) -> Electron main process -> Python overlay bridge -> local Vosk / local LM Studio.

The renderer has no Node access or arbitrary process execution. Query bridge checks loopback endpoint and loaded model identifiers; no cloud API is called. Chat storage is disabled at the local API. The overlay is answer-only, not agent execution.

```powershell
# Python bridge regression tests, from Bappu root
.\.venv\Scripts\python.exe -B -m unittest tests.test_overlay_bridge
# Existing React build, from second-cursor
npm.cmd run build
```
