"""YOLOX-s ONNX vehicle detector plus polygon coverage occupancy adapter (Apache-2.0 weights)."""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort

from backend.vision import (
    Crop,
    Observation,
    Space,
    box_polygon_coverage,
    check_visibility,
)

DETECTOR_MODEL_ID = "detector-yolox-v1"
VEHICLE_CLASSES = {2: "car", 3: "motorcycle", 5: "bus", 7: "truck"}


@dataclass(frozen=True)
class Detection:
    box_xyxy: tuple[float, float, float, float]
    score: float
    class_id: int
    label: str


def _preprocess(img: np.ndarray, input_size: tuple[int, int] = (640, 640)) -> tuple[np.ndarray, float]:
    padded = np.full((input_size[0], input_size[1], 3), 114, dtype=np.uint8)
    ratio = min(input_size[0] / img.shape[0], input_size[1] / img.shape[1])
    new_w = max(1, int(img.shape[1] * ratio))
    new_h = max(1, int(img.shape[0] * ratio))
    resized = cv2.resize(img, (new_w, new_h), interpolation=cv2.INTER_LINEAR).astype(np.uint8)
    padded[:new_h, :new_w] = resized
    chw = np.ascontiguousarray(padded.transpose(2, 0, 1), dtype=np.float32)
    return chw[None, :, :, :], ratio


def _decode_outputs(outputs: np.ndarray, input_size: tuple[int, int] = (640, 640)) -> np.ndarray:
    pred = outputs.copy()
    grids = []
    expanded_strides = []
    for stride in (8, 16, 32):
        hsize = input_size[0] // stride
        wsize = input_size[1] // stride
        xv, yv = np.meshgrid(np.arange(wsize), np.arange(hsize))
        grid = np.stack((xv, yv), 2).reshape(1, -1, 2)
        grids.append(grid)
        expanded_strides.append(np.full((*grid.shape[:2], 1), stride))
    cat_grids = np.concatenate(grids, 1)
    cat_strides = np.concatenate(expanded_strides, 1)
    pred[..., :2] = (pred[..., :2] + cat_grids) * cat_strides
    pred[..., 2:4] = np.exp(pred[..., 2:4]) * cat_strides
    return pred[0]


def _nms(boxes: np.ndarray, scores: np.ndarray, threshold: float) -> list[int]:
    x1, y1, x2, y2 = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
    areas = (x2 - x1 + 1.0) * (y2 - y1 + 1.0)
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while order.size > 0:
        idx = int(order[0])
        keep.append(idx)
        if order.size == 1:
            break
        xx1 = np.maximum(x1[idx], x1[order[1:]])
        yy1 = np.maximum(y1[idx], y1[order[1:]])
        xx2 = np.minimum(x2[idx], x2[order[1:]])
        yy2 = np.minimum(y2[idx], y2[order[1:]])
        inter = np.maximum(0.0, xx2 - xx1 + 1.0) * np.maximum(0.0, yy2 - yy1 + 1.0)
        iou = inter / (areas[idx] + areas[order[1:]] - inter)
        order = order[np.where(iou <= threshold)[0] + 1]
    return keep


class DetectorYoloxAdapter:
    """COCO-pretrained YOLOX-s vehicle detector with polygon coverage matching."""

    def __init__(
        self,
        onnx_path: Path,
        *,
        model_bytes: bytes | None = None,
        model_id: str = DETECTOR_MODEL_ID,
        score_threshold: float = 0.25,
        nms_threshold: float = 0.45,
        coverage_threshold: float = 0.25,
        input_size: tuple[int, int] = (640, 640),
    ):
        self.model_id = model_id
        self.score_threshold = score_threshold
        self.nms_threshold = nms_threshold
        self.coverage_threshold = coverage_threshold
        self.input_size = input_size
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        self.session = ort.InferenceSession(
            model_bytes if model_bytes is not None else str(onnx_path),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        self.input_name = self.session.get_inputs()[0].name
        self._crop_cache: dict[tuple[int, int, str], Crop] = {}

    def _crop(self, space: Space, width: int, height: int) -> Crop:
        key = (width, height, f"{space.spaceId}:{space.polygon}")
        cached = self._crop_cache.get(key)
        if cached is None:
            cached = Crop(space, width, height)
            if len(self._crop_cache) > 512:
                self._crop_cache.clear()
            self._crop_cache[key] = cached
        return cached

    def detect_vehicles(self, frame: np.ndarray) -> list[Detection]:
        tensor, ratio = _preprocess(frame, self.input_size)
        raw_out = self.session.run(None, {self.input_name: tensor})[0]
        predictions = _decode_outputs(np.asarray(raw_out, dtype=np.float32), self.input_size)
        boxes = predictions[:, :4]
        cls_scores = predictions[:, 4:5] * predictions[:, 5:]
        cls_ids = cls_scores.argmax(axis=1)
        best_scores = cls_scores[np.arange(len(cls_ids)), cls_ids]
        vehicle_mask = np.isin(cls_ids, list(VEHICLE_CLASSES.keys())) & (best_scores >= self.score_threshold)
        if not vehicle_mask.any():
            return []
        sel_boxes = boxes[vehicle_mask]
        sel_scores = best_scores[vehicle_mask]
        sel_cls = cls_ids[vehicle_mask]
        xyxy = np.empty_like(sel_boxes)
        xyxy[:, 0] = (sel_boxes[:, 0] - sel_boxes[:, 2] * 0.5) / ratio
        xyxy[:, 1] = (sel_boxes[:, 1] - sel_boxes[:, 3] * 0.5) / ratio
        xyxy[:, 2] = (sel_boxes[:, 0] + sel_boxes[:, 2] * 0.5) / ratio
        xyxy[:, 3] = (sel_boxes[:, 1] + sel_boxes[:, 3] * 0.5) / ratio
        keep = _nms(xyxy, sel_scores, self.nms_threshold)
        return [
            Detection(
                box_xyxy=(float(xyxy[i, 0]), float(xyxy[i, 1]), float(xyxy[i, 2]), float(xyxy[i, 3])),
                score=float(sel_scores[i]),
                class_id=int(sel_cls[i]),
                label=VEHICLE_CLASSES[int(sel_cls[i])],
            )
            for i in keep
        ]

    def observe_frame(
        self, frame: np.ndarray, spaces: Sequence[Space], *, reference: np.ndarray | None = None
    ) -> dict[str, Observation]:
        del reference
        return self.observe_detections(frame, spaces, self.detect_vehicles(frame))

    def observe_detections(
        self,
        frame: np.ndarray,
        spaces: Sequence[Space],
        detections: Sequence[Detection],
        *,
        min_score: float | None = None,
        coverage_threshold: float | None = None,
    ) -> dict[str, Observation]:
        """Judge each bay from detections already computed for `frame`.

        `min_score` and `coverage_threshold` override this adapter's settings, which lets an evaluation score
        several threshold pairs from one detection pass. Filtering by score before overlap is exact because
        non-maximum suppression never lets a lower-scored box remove a higher-scored one.
        """
        cutoff = self.coverage_threshold if coverage_threshold is None else coverage_threshold
        if min_score is not None:
            detections = [d for d in detections if d.score >= min_score]
        height, width = int(frame.shape[0]), int(frame.shape[1])
        observations: dict[str, Observation] = {}
        for space in spaces:
            crop = self._crop(space, width, height)
            gray = cv2.cvtColor(frame[crop.region], cv2.COLOR_BGR2GRAY)[crop.mask]
            if not check_visibility(gray, dark_threshold=14):
                observations[space.spaceId] = Observation("UNKNOWN", None, "poor_visibility")
                continue
            best_cov = 0.0
            best_score = 0.0
            for det in detections:
                cov = box_polygon_coverage(det.box_xyxy, crop.polygon_pixels)
                if cov > best_cov:
                    best_cov = cov
                    best_score = det.score
            if best_cov >= cutoff:
                conf = round(min(1.0, max(best_cov, best_score)), 3)
                observations[space.spaceId] = Observation("OCCUPIED", conf, "vehicle_overlap")
            else:
                conf = round(max(0.5, 1.0 - best_cov), 3)
                observations[space.spaceId] = Observation("FREE", conf, "no_vehicle_overlap")
        return observations
