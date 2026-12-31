"""Capture, load, resize, and annotate screenshot images."""

import mimetypes,hashlib
from uuid import uuid4
from dataclasses import asdict
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

from .types import ActionResponse, CaptureInfo


def describe_frame_change(original, fresh):
    """Describe an already rejected pair. Bounds use full capture pixels, right/bottom exclusive."""
    old_bytes, old_info = original
    new_bytes, new_info = fresh
    old_meta, new_meta = asdict(old_info), asdict(new_info)
    old_meta.pop("image_path",None);new_meta.pop("image_path",None)
    detail = {
        "metadata_changes": {
            key: {"before": value, "after": new_meta[key]}
            for key, value in old_meta.items() if value != new_meta[key]
        },
        "image_bytes_changed": old_bytes != new_bytes,
    }
    if not detail["image_bytes_changed"]:
        return detail
    try:
        with Image.open(BytesIO(old_bytes)) as before, Image.open(BytesIO(new_bytes)) as after:
            if before.size != after.size:
                detail["image_sizes"] = {"before": before.size, "after": after.size}
            else:
                diff = ImageChops.difference(before.convert("RGB"), after.convert("RGB"))
                detail["rgb_change_bounds"] = diff.getbbox()
                red, green, blue = diff.split()
                counts = ImageChops.lighter(ImageChops.lighter(red, green), blue).histogram()
                detail["changed_rgb_pixels"] = sum(counts[1:])
    except (OSError, ValueError, Image.DecompressionBombError):
        detail["pixel_comparison"] = "unavailable"
    return detail


def _read_image_size(image_bytes: bytes) -> tuple[int, int]:
    """Read image dimensions using Pillow."""
    with Image.open(BytesIO(image_bytes)) as img:
        return img.size


def _maybe_resize_image(
    image_bytes: bytes,
    mime_type: str,
    max_side: int | None,
) -> tuple[bytes, str, int, int]:
    """Optionally downscale large screenshots before sending."""
    with Image.open(BytesIO(image_bytes)) as img:
        if not max_side or max(img.width, img.height) <= max_side:
            return image_bytes, mime_type, img.width, img.height

        img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        out = BytesIO()
        img.save(out, format="PNG", optimize=True)
        return out.getvalue(), "image/png", img.width, img.height


def frame_metadata(image_bytes, capture, width, height, mime_type):
    """Identity and geometry only; no screenshot bytes or filesystem path."""
    return {"id":uuid4().hex,"sha256":hashlib.sha256(image_bytes).hexdigest(),
            "byte_count":len(image_bytes),"submitted_width":width,"submitted_height":height,
            "capture_width":capture.width,"capture_height":capture.height,
            "offset_x":capture.offset_x,"offset_y":capture.offset_y,"mime_type":mime_type,
            "monitor":capture.monitor,"source":capture.source}

def capture_screen(monitor_index: int = 1) -> tuple[bytes, CaptureInfo]:
    """Capture a live screenshot using ``mss``.

    monitor_index:
        0 = all monitors combined (virtual desktop)
        1 = primary monitor (default)
        2+ = secondary monitors
    """
    try:
        import mss
        from mss import tools
    except ImportError as exc:
        raise RuntimeError(
            "The 'mss' package is required for live screen capture. "
            "Install it with: python -m pip install mss"
        ) from exc

    with mss.mss() as sct:
        if monitor_index < 0 or monitor_index >= len(sct.monitors):
            raise ValueError(
                f"Invalid monitor index {monitor_index}. "
                f"Available indices: 0 to {len(sct.monitors) - 1}."
            )
        monitor = sct.monitors[monitor_index]
        shot = sct.grab(monitor)
        png_bytes = tools.to_png(shot.rgb, shot.size)

    info = CaptureInfo(
        width=shot.size.width,
        height=shot.size.height,
        offset_x=int(monitor.get("left", 0)),
        offset_y=int(monitor.get("top", 0)),
        monitor=monitor_index,
        source="screen",
        mime_type="image/png",
    )
    return png_bytes, info


def load_image(image_path: Path) -> tuple[bytes, CaptureInfo]:
    """Load an existing screenshot from disk."""
    if not image_path.is_file():
        raise FileNotFoundError(f"Screenshot file not found: {image_path}")

    image_bytes = image_path.read_bytes()
    mime_type, _ = mimetypes.guess_type(str(image_path))
    if not mime_type or not mime_type.startswith("image/"):
        mime_type = "image/png"

    width, height = _read_image_size(image_bytes)
    info = CaptureInfo(
        width=width,
        height=height,
        offset_x=0,
        offset_y=0,
        monitor=None,
        source="file",
        image_path=str(image_path),
        mime_type=mime_type,
    )
    return image_bytes, info


def annotate_image(image_bytes: bytes, response: ActionResponse, output_path: Path) -> None:
    """Save a debug copy of the screenshot with the predicted bbox and click point drawn."""
    with Image.open(BytesIO(image_bytes)).convert("RGBA") as img:
        draw = ImageDraw.Draw(img)

        if response.bbox:
            b = response.bbox
            draw.rectangle([b["x1"], b["y1"], b["x2"], b["y2"]], outline=(0, 255, 128, 255), width=3)

        if response.actions:
            previous_point: tuple[int, int] | None = None
            for index, step in enumerate(response.actions, start=1):
                if step.coordinates is None:
                    continue
                cx, cy = step.coordinates["x"], step.coordinates["y"]
                if previous_point is not None:
                    draw.line([previous_point, (cx, cy)], fill=(255, 180, 0, 255), width=2)
                draw.ellipse([cx - 14, cy - 14, cx + 14, cy + 14], outline=(255, 50, 50, 255), width=3)
                draw.text((cx + 16, cy + 10), str(index), fill=(255, 50, 50, 255))
                previous_point = (cx, cy)
        elif response.coordinates:
            cx, cy = response.coordinates["x"], response.coordinates["y"]
            r = 14
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(255, 50, 50, 255), width=3)
            draw.line([cx - r - 6, cy, cx + r + 6, cy], fill=(255, 50, 50, 255), width=2)
            draw.line([cx, cy - r - 6, cx, cy + r + 6], fill=(255, 50, 50, 255), width=2)

        if not response.actions and response.end_coordinates and response.coordinates:
            ex, ey = response.end_coordinates["x"], response.end_coordinates["y"]
            cx, cy = response.coordinates["x"], response.coordinates["y"]
            draw.line([cx, cy, ex, ey], fill=(255, 180, 0, 255), width=3)
            draw.ellipse([ex - 8, ey - 8, ex + 8, ey + 8], outline=(255, 180, 0, 255), width=3)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        img.convert("RGB").save(output_path)
