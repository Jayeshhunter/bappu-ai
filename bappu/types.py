"""Data passed between capture, model inference, and action dispatch."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class CaptureInfo:
    """Metadata describing the image sent to the vision model."""

    width: int
    height: int
    offset_x: int = 0
    offset_y: int = 0
    monitor: int | None = None
    source: str = "screen"
    image_path: str | None = None
    mime_type: str = "image/png"


@dataclass
class ActionResponse:
    """Screenshot-grounded answer with optional suggested action metadata."""

    answer: str
    found: bool
    action: str
    target: str | None
    coordinates: dict[str, int] | None
    screen_coordinates: dict[str, int] | None
    bbox: dict[str, int] | None
    screen_bbox: dict[str, int] | None
    end_coordinates: dict[str, int] | None
    screen_end_coordinates: dict[str, int] | None
    text: str | None
    keys: list[str]
    direction: str | None
    amount: int | None
    wait_seconds: float | None
    confidence: float | None
    reason: str
    task_complete: bool
    needs_screenshot: bool
    coord_space: str
    image_size: dict[str, int]
    monitor_offset: dict[str, int]
    model: str
    model_input_path: str
    actions: list[ActionStep] = field(default_factory=list)
    raw_coordinates: dict[str, Any] = field(default_factory=dict)
    raw_response: str = ""
    loopback_required: bool = False
    task_state: dict[str, Any] = field(default_factory=dict)
    next_step: str | None = None
    model_input_paths: list[str] = field(default_factory=list)
    model_input_frames: list[dict[str, Any]] = field(default_factory=list)
    reasoning_separated: bool = False
    protocol_metrics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ActionStep:
    """One ordered, screenshot-grounded action proposed by the model."""

    action: str
    found: bool
    target: str | None
    coordinates: dict[str, int] | None
    screen_coordinates: dict[str, int] | None
    end_coordinates: dict[str, int] | None
    screen_end_coordinates: dict[str, int] | None
    text: str | None
    keys: list[str]
    direction: str | None
    amount: int | None
    wait_seconds: float | None
    element_id: str | None = None
