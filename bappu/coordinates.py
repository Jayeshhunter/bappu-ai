"""Map model coordinates between submitted images, captures, and desktop space."""

from typing import Any


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def _to_image_coord(
    value: Any,
    axis_size: int,
    coord_mode: str,
) -> int:
    if type(value) not in (int, float) or not 0 <= value <= (1000 if coord_mode == "normalized" else axis_size - 1) or value != int(value):
        return None
    if coord_mode == "normalized":
        # Endpoint 1000 maps to the last valid pixel; 1 is always 1/1000.
        return min(axis_size - 1, round(value * axis_size / 1000))
    return int(value)

def _parse_point(raw_point, width, height, coord_mode):
    return _parse_action_point(raw_point, width, height, coord_mode)

def _model_control_context(context, capture, send_width, send_height, coord_mode):
    evidence = context.get("control_evidence")
    if not evidence or not evidence.get("actionable_controls"):
        return context
    max_x, max_y = (1000, 1000) if coord_mode == "normalized" else (send_width - 1, send_height - 1)
    width, height = (1000, 1000) if coord_mode == "normalized" else (send_width, send_height)
    items = []
    for control in evidence["actionable_controls"]:
        left, top, right, bottom = control["desktop_bounds"]
        x = (left + right) // 2 - capture.offset_x
        y = (top + bottom) // 2 - capture.offset_y
        if 0 <= x < capture.width and 0 <= y < capture.height:
            point = {
                "x": _clamp(round(x * width / capture.width), 0, max_x),
                "y": _clamp(round(y * height / capture.height), 0, max_y),
            }
            items.append({"name": control["name"], "role": control["role"], "center_in_action_units": point})
    return context | {"control_evidence": evidence | {"actionable_controls": items}}


def _parse_action_point(point, width, height, coord_mode):
    if isinstance(point, dict):
        values = (point.get("x"), point.get("y"))
    elif isinstance(point, (list, tuple)) and len(point) == 2:
        values = point
    else:
        return None

    limits = (1000, 1000) if coord_mode == "normalized" else (width - 1, height - 1)
    for value, limit in zip(values, limits):
        if (type(value) not in (int, float) or not 0 <= value <= limit
                or value != int(value)):
            return None
    x, y = values
    if coord_mode == "normalized":
        x = _clamp(round(x * width / 1000), 0, width - 1)
        y = _clamp(round(y * height / 1000), 0, height - 1)
    return {"x": int(x), "y": int(y)}


def _parse_bbox(raw_bbox, width, height, coord_mode):
    if isinstance(raw_bbox,dict):
        vals=[raw_bbox.get(k) for k in ('x1','y1','x2','y2')]
    elif isinstance(raw_bbox,(list,tuple)) and len(raw_bbox)==4:
        vals=raw_bbox
    else:return None
    points=[_to_image_coord(v,size,coord_mode) for v,size in zip(vals,(width,height,width,height))]
    if any(x is None for x in points):return None
    x1,y1,x2,y2=points
    return dict(x1=min(x1,x2),y1=min(y1,y2),x2=max(x1,x2),y2=max(y1,y2))

def _scale_point(
    point: dict[str, int] | None,
    source_width: int,
    source_height: int,
    target_width: int,
    target_height: int,
) -> dict[str, int] | None:
    """Map coordinates from the resized model image to the original screenshot."""
    if point is None:
        return None
    return {
        "x": _clamp(round(point["x"] * target_width / max(source_width, 1)), 0, target_width - 1),
        "y": _clamp(round(point["y"] * target_height / max(source_height, 1)), 0, target_height - 1),
    }


def _scale_bbox(
    bbox: dict[str, int] | None,
    source_width: int,
    source_height: int,
    target_width: int,
    target_height: int,
) -> dict[str, int] | None:
    if bbox is None:
        return None
    p1 = _scale_point(
        {"x": bbox["x1"], "y": bbox["y1"]},
        source_width, source_height, target_width, target_height,
    )
    p2 = _scale_point(
        {"x": bbox["x2"], "y": bbox["y2"]},
        source_width, source_height, target_width, target_height,
    )
    return {"x1": p1["x"], "y1": p1["y"], "x2": p2["x"], "y2": p2["y"]}


def _apply_offset_point(point: dict[str, int] | None, offset_x: int, offset_y: int) -> dict[str, int] | None:
    if point is None:
        return None
    return {"x": point["x"] + offset_x, "y": point["y"] + offset_y}


def _apply_offset_bbox(bbox: dict[str, int] | None, offset_x: int, offset_y: int) -> dict[str, int] | None:
    if bbox is None:
        return None
    return {
        "x1": bbox["x1"] + offset_x,
        "y1": bbox["y1"] + offset_y,
        "x2": bbox["x2"] + offset_x,
        "y2": bbox["y2"] + offset_y,
    }
