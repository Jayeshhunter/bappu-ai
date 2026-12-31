"""Command line entry point and public imports for Screen Agent."""

from bappu.actions import execute_action, execute_actions, guarded_click
from bappu.agent import ScreenAgent
from bappu.cli import build_parser, main
from bappu.imaging import annotate_image, capture_screen, load_image
from bappu.lmstudio_http import list_models, normalize_base_url
from bappu.responses import ModelResponseError, extract_json_object
from bappu.types import ActionResponse, ActionStep, CaptureInfo


if __name__ == "__main__":
    raise SystemExit(main())
