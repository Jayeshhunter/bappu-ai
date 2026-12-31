import argparse
import json
import os
import queue
import sys
import time
from datetime import datetime
from pathlib import Path

from .cli import main as screen_agent_main
from .types import CaptureInfo


SCREENSHOT_COUNT = 5
SCREENSHOT_INTERVAL_SECONDS = 1
CAPTURE_DURATION_SECONDS = 5


def capture_screenshots() -> list[tuple[bytes,CaptureInfo]]:
    """Capture a short sequence only in memory, never create session image files."""
    import mss
    from mss import tools
    frames=[]
    with mss.mss() as screenshotter:
        monitor=screenshotter.monitors[0];start_time=time.monotonic();deadline=start_time+CAPTURE_DURATION_SECONDS
        for index in range(SCREENSHOT_COUNT):
            if index:time.sleep(max(0,start_time+index*SCREENSHOT_INTERVAL_SECONDS-time.monotonic()))
            image=screenshotter.grab(monitor)
            raw=tools.to_png(image.rgb,image.size)
            frames.append((raw,CaptureInfo(image.size.width,image.size.height,offset_x=int(monitor.get('left',0)),offset_y=int(monitor.get('top',0)),monitor=0)))
        time.sleep(max(0,deadline-time.monotonic()))
    return frames

def transcribe_voice(model_path: Path, seconds: float = 15) -> str:
    """Record one utterance and convert it to text with local Vosk."""
    import sounddevice as sd
    from vosk import KaldiRecognizer, Model

    model = Model(str(model_path))
    config = sd.query_devices(kind="input")
    sample_rate = int(config["default_samplerate"])
    recognizer = KaldiRecognizer(model, sample_rate)
    blocks: queue.Queue[bytes] = queue.Queue()

    def collect(indata, frames, time_info, status):
        if status:
            print(status, file=sys.stderr)
        blocks.put(bytes(indata))

    print("Speak your instruction now.", file=sys.stderr, flush=True)
    with sd.RawInputStream(
        samplerate=sample_rate, blocksize=0, dtype="int16", channels=1, callback=collect
    ):
        deadline = time.monotonic() + seconds
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                block = blocks.get(timeout=remaining)
            except queue.Empty:
                break
            if recognizer.AcceptWaveform(block):
                text = json.loads(recognizer.Result()).get("text", "").strip()
                if text:
                    return text
        return json.loads(recognizer.FinalResult()).get("text", "").strip()


def run_instruction(instruction: str, execute: bool = False, *, planner_model=None, executor_model=None, planner_input=None, transport=None, single_model=False, max_tokens=None, hybrid=False, native_patterns=False, langgraph=False) -> int:
    if execute:
        flags = ["--execute"]
        if hybrid:
            flags.append("--hybrid")
        if langgraph:
            flags.append("--langgraph")
        if native_patterns:
            flags.append("--native-patterns")
        if transport:
            flags.extend(("--transport", transport))
        if single_model:
            flags.append("--single-model")
        if max_tokens is not None:
            flags.extend(("--max-tokens", str(max_tokens)))
        if planner_model:
            flags.extend(("--planner-model", planner_model))
        if planner_input:
            flags.extend(("--planner-input", planner_input))
        if executor_model:
            flags.extend(("--executor-model", executor_model))
        return screen_agent_main([*flags, "--", instruction])

    frame = capture_screenshots()[-1]
    print(f"Sending the latest screenshot to Screen Agent with instruction: {instruction}")
    flags = ["--transport", transport] if transport else []
    return screen_agent_main([*flags, "--", instruction],captured_frame=frame)


def main() -> int:
    parser = argparse.ArgumentParser(description="Send a typed or spoken instruction to Screen Agent.")
    parser.add_argument("instruction", nargs="?", help="A typed question or instruction.")
    parser.add_argument("--execute", action="store_true", help="Start a persistent live desktop task.")
    parser.add_argument("--langgraph", action="store_true", help="Experimental local LangGraph orchestration.")
    parser.add_argument("--hybrid", action="store_true", help="Opt in to hybrid desktop execution.")
    parser.add_argument("--native-patterns", action="store_true", help="Experimental guarded native UIA patterns.")
    planners = parser.add_mutually_exclusive_group()
    planners.add_argument("--planner-model", help="Optional model for planning only.")
    planners.add_argument("--single-model", action="store_true", help="Use one model for every phase.")
    parser.add_argument("--transport", choices=("http", "websocket"))
    parser.add_argument("--max-tokens", type=int)
    parser.add_argument("--planner-input", choices=("text", "vision"))
    parser.add_argument("--executor-model", help="Model for acting and verification.")
    parser.add_argument("--voice", action="store_true", help="Transcribe one microphone utterance locally.")
    parser.add_argument("--vosk-model", type=Path, default=os.environ.get("VOSK_MODEL_PATH"),
                        help="Local extracted Vosk model directory.")
    args = parser.parse_args()
    if args.native_patterns and not (args.hybrid or args.langgraph):
        parser.error("--native-patterns requires --hybrid")
    if (args.hybrid or args.langgraph) and not args.execute:
        parser.error("--hybrid requires --execute")
    if (args.planner_model or args.executor_model or args.planner_input or args.single_model or args.max_tokens is not None) and not args.execute:
        parser.error("model routing options require --execute")
    if args.voice and args.instruction:
        parser.error("provide either an instruction or --voice")
    if args.voice and (not args.vosk_model or not args.vosk_model.is_dir()):
        parser.error("--voice needs --vosk-model or VOSK_MODEL_PATH pointing to an extracted Vosk model")

    try:
        if args.voice:
            instruction = transcribe_voice(args.vosk_model)
            if instruction:
                print(f"Heard: {instruction}", file=sys.stderr, flush=True)
        else:
            instruction = args.instruction or input("Enter an instruction for Screen Agent: ").strip()
        if not instruction:
            parser.error("an instruction is required")
        return run_instruction(
            instruction, execute=args.execute, planner_model=args.planner_model, executor_model=args.executor_model,
            planner_input=args.planner_input, transport=args.transport, single_model=args.single_model,
            max_tokens=args.max_tokens,
            **({"hybrid": True} if args.hybrid else {}),
            **({"native_patterns": True} if args.native_patterns else {}),
            **({"langgraph": True} if args.langgraph else {}),
        )
    except KeyboardInterrupt:
        print("\nStopped listening.", file=sys.stderr)
        return 130
    except (RuntimeError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
