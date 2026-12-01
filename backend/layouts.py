"""Safe import/export of parking bay layouts from PKLot XML and app JSON."""

import json
import math
from itertools import combinations
from typing import Any

import cv2
import numpy as np
from defusedxml import ElementTree as SafeET

from backend.vision import Space, is_convex_simple_polygon, validate_spaces

MAX_LAYOUT_BYTES = 1024 * 1024
MAX_LAYOUT_SPACES = 256


class LayoutError(ValueError):
    """Raised when an imported bay layout is invalid or unsafe."""


def _space_id(raw_id: str, index: int) -> str:
    cleaned = "".join(ch for ch in raw_id.strip().upper() if ch.isalnum() or ch in ("_", "-"))
    if not cleaned:
        cleaned = f"S{index + 1:03d}"
    elif cleaned.isdigit():
        cleaned = f"S{int(cleaned):03d}"
    return cleaned[:16]


def _contour_points(space_el: Any, width: int, height: int) -> list[list[float]]:
    contour = space_el.find("contour")
    pts: list[list[float]] = []
    if contour is not None:
        for pt in contour.findall("point"):
            x = float(pt.attrib["x"]) / width
            y = float(pt.attrib["y"]) / height
            pts.append([round(max(0.0, min(1.0, x)), 6), round(max(0.0, min(1.0, y)), 6)])
    if len(pts) >= 3:
        return pts
    rect = space_el.find("rotatedRect")
    if rect is None:
        return []
    center = rect.find("center")
    size = rect.find("size")
    angle_el = rect.find("angle")
    if center is None or size is None:
        return []
    cx, cy = float(center.attrib["x"]), float(center.attrib["y"])
    rw, rh = float(size.attrib["w"]), float(size.attrib["h"])
    deg = float(angle_el.attrib["d"]) if angle_el is not None else 0.0
    rad = math.radians(deg)
    cos_a, sin_a = math.cos(rad), math.sin(rad)
    dx, dy = rw * 0.5, rh * 0.5
    corners = [(-dx, -dy), (dx, -dy), (dx, dy), (-dx, dy)]
    out: list[list[float]] = []
    for lx, ly in corners:
        px = (cx + lx * cos_a - ly * sin_a) / width
        py = (cy + lx * sin_a + ly * cos_a) / height
        out.append([round(max(0.0, min(1.0, px)), 6), round(max(0.0, min(1.0, py)), 6)])
    return out


def _make_spaces_disjoint(spaces: list[Space], width: int, height: int) -> list[Space]:
    """Pull vertices of overlapping adjacent stalls slightly toward each polygon's centroid."""
    polys = [np.asarray(space.polygon, dtype=np.float64) for space in spaces]
    for _ in range(18):
        changed = False
        hulls = [
            cv2.convexHull(
                np.rint(pts * [width, height]).clip([0, 0], [width - 1, height - 1]).astype(np.float32)
            )
            for pts in polys
        ]
        for i, j in combinations(range(len(polys)), 2):
            area, _ = cv2.intersectConvexConvex(hulls[i], hulls[j])
            if area > 0:
                for idx in (i, j):
                    center = polys[idx].mean(axis=0)
                    polys[idx] = np.clip(center + (polys[idx] - center) * 0.94, 0.0, 1.0)
                changed = True
        if not changed:
            break
    out: list[Space] = []
    for space, pts in zip(spaces, polys):
        rounded = [[round(float(x), 6), round(float(y), 6)] for x, y in pts]
        out.append(Space.model_validate({"spaceId": space.spaceId, "polygon": rounded}, context={"width": width, "height": height}))
    validate_spaces(out, width, height)
    return out


def parse_pklot_xml(
    xml_bytes: bytes,
    width: int,
    height: int,
    *,
    require_labels: bool = False,
    make_disjoint: bool = False,
) -> tuple[list[Space], list[str | None]]:
    """Parse PKLot annotation XML safely via defusedxml into Space models and optional labels."""
    if len(xml_bytes) > MAX_LAYOUT_BYTES:
        raise LayoutError("layout_too_large")
    if width <= 0 or height <= 0:
        raise LayoutError("invalid_dimensions")
    try:
        root = SafeET.fromstring(xml_bytes)
    except Exception as exc:
        raise LayoutError("invalid_xml") from exc

    spaces: list[Space] = []
    labels: list[str | None] = []
    seen_ids: set[str] = set()
    for idx, space_el in enumerate(root.findall("space")):
        if len(spaces) >= MAX_LAYOUT_SPACES:
            break
        occ_attr = space_el.attrib.get("occupied")
        label: str | None = None
        if occ_attr == "1":
            label = "OCCUPIED"
        elif occ_attr == "0":
            label = "FREE"
        elif require_labels:
            continue
        raw_id = space_el.attrib.get("id", str(idx + 1))
        bay_id = _space_id(raw_id, idx)
        while bay_id in seen_ids:
            bay_id = f"{bay_id[:12]}-{len(seen_ids) + 1}"
        pts = _contour_points(space_el, width, height)
        if len(pts) < 3 or len(pts) > 8 or not is_convex_simple_polygon(pts):
            continue
        space = Space.model_validate({"spaceId": bay_id, "polygon": pts})
        seen_ids.add(bay_id)
        spaces.append(space)
        labels.append(label)
    if not spaces:
        raise LayoutError("empty_layout")
    if make_disjoint:
        spaces = _make_spaces_disjoint(spaces, width, height)
    return spaces, labels


def parse_json_layout(json_bytes: bytes, width: int, height: int) -> list[Space]:
    """Parse and validate an exported JSON layout."""
    if len(json_bytes) > MAX_LAYOUT_BYTES:
        raise LayoutError("layout_too_large")
    try:
        payload = json.loads(json_bytes.decode("utf-8"))
    except Exception as exc:
        raise LayoutError("invalid_json") from exc
    raw_spaces = payload.get("spaces") if isinstance(payload, dict) else payload
    if not isinstance(raw_spaces, list) or not (1 <= len(raw_spaces) <= MAX_LAYOUT_SPACES):
        raise LayoutError("invalid_layout")
    spaces = [Space.model_validate(item, context={"width": width, "height": height}) for item in raw_spaces]
    validate_spaces(spaces, width, height)
    return spaces


def export_json_layout(spaces: list[Space], source_id: str | None = None) -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "sourceId": source_id,
        "spaces": [space.model_dump() for space in spaces],
    }
