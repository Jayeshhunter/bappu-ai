"""Defaults and workspace paths shared by the Python entry points."""

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCREENSHOT_ROOT = PROJECT_ROOT / "screenshots"
TASK_DB = PROJECT_ROOT / "tasks" / "desktop.sqlite3"

DEFAULT_BASE_URL = os.environ.get("LM_STUDIO_URL", "http://localhost:1234/api/v1")
DEFAULT_MODEL = os.environ.get("LM_STUDIO_MODEL", "qwen/qwen3-vl-4b")
DEFAULT_MAX_TOKENS = 2048
DEFAULT_TIMEOUT = 120
DEFAULT_TRANSPORT = os.environ.get("LM_STUDIO_TRANSPORT", "http")

DESKTOP_PLANNER_MODEL = "mellum2.1-12b-a2.5b-thinking"
DESKTOP_EXECUTOR_MODEL = "ui-tars-1.5-7b"
DESKTOP_PLANNER_MAX_TOKENS = 4096
MAX_FOLLOW_UP_SCREENSHOTS = 10  # Fresh observations after the first screenshot.
MAX_TOTAL_ACTIONS = 50  # Whole-task safety cap.
