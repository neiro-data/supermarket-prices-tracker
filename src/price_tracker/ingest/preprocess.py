"""Image preprocessing for OCR: paper crop, upscale, deskew, adaptive threshold."""

from dataclasses import dataclass
from typing import NamedTuple, cast

import cv2
import numpy as np
from numpy.typing import NDArray
from PIL import Image

_MAX_SKEW_DEG = 15.0
_PAPER_MAX_SAT = 60  # HSV S (0-255): paper is low-saturation
_PAPER_MIN_VAL = 150  # HSV V (0-255): paper is bright
_MIN_AREA_FRAC = 0.15  # below: no paper found
_MAX_AREA_FRAC = 0.97  # above: already a scan / crop / PDF page
_CLOSE_KERNEL_FRAC = 0.02  # close kernel side = max(5, round(w * frac)) | 1
_CROP_MARGIN_FRAC = 0.01  # margin per side, as a fraction of width / height
_USE_PAPER_ANGLE = False  # use paper minAreaRect as skew source instead of text

Gray = NDArray[np.uint8]  # cv2 stubs return wider dtypes; casts below keep mypy strict
RGB = NDArray[np.uint8]  # (H, W, 3)


class Stage(NamedTuple):
    """A named intermediate image of the preprocessing pipeline."""

    name: str
    image: Gray


@dataclass(frozen=True)
class CropInfo:
    """Outcome of the paper crop."""

    applied: bool
    reason: str  # "ok" | "no paper found" | "paper too small" | "covers frame"
    bbox: tuple[int, int, int, int] | None  # (x, y, w, h) in original pixels, margin included
    area_frac: float  # largest contour area / frame area (0.0 if none)
    angle: float | None = None  # paper minAreaRect angle, normalised and clamped


def to_grayscale(img: Image.Image) -> Gray:
    """Convert a PIL image to a 2-D uint8 grayscale array."""
    return np.asarray(img.convert("L"), dtype=np.uint8)


def to_rgb(img: Image.Image) -> RGB:
    """Convert a PIL image to an (H, W, 3) uint8 array."""
    return np.asarray(img.convert("RGB"), dtype=np.uint8)


def paper_mask(rgb: RGB) -> Gray:
    """0/255 mask of bright, low-saturation pixels (receipt paper), gaps closed."""
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    mask = cv2.inRange(hsv, (0, 0, _PAPER_MIN_VAL), (179, _PAPER_MAX_SAT, 255))
    k = max(5, round(rgb.shape[1] * _CLOSE_KERNEL_FRAC)) | 1
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (k, k))
    return cast(Gray, cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel))


def _normalise_angle(angle: float) -> float:
    """Normalise OpenCV's minAreaRect angle to (-45, 45], clamped to +-15."""
    if angle > 45:
        angle -= 90
    elif angle < -45:
        angle += 90
    return max(-_MAX_SKEW_DEG, min(_MAX_SKEW_DEG, angle))


def _paper_angle(contour: NDArray[np.int32]) -> float:
    return _normalise_angle(float(cv2.minAreaRect(contour)[-1]))


def crop_to_paper(rgb: RGB, mask: Gray | None = None) -> tuple[Gray, CropInfo]:
    """Crop to the receipt paper (background filled white); unchanged gray if not found."""
    gray = cast(Gray, cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY))
    if mask is None:
        mask = paper_mask(rgb)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return gray, CropInfo(False, "no paper found", None, 0.0)
    c = max(contours, key=cv2.contourArea)
    h, w = gray.shape
    area_frac = float(cv2.contourArea(c)) / (h * w)
    if area_frac < _MIN_AREA_FRAC:
        return gray, CropInfo(False, "paper too small", None, area_frac)
    if area_frac > _MAX_AREA_FRAC:
        return gray, CropInfo(False, "covers frame", None, area_frac)
    fill = np.zeros_like(gray)
    cv2.drawContours(fill, [c], -1, 255, thickness=cv2.FILLED)
    gray[fill == 0] = 255
    x, y, bw, bh = cv2.boundingRect(c)
    mx, my = round(_CROP_MARGIN_FRAC * w), round(_CROP_MARGIN_FRAC * h)
    x0, y0 = max(0, x - mx), max(0, y - my)
    x1, y1 = min(w, x + bw + mx), min(h, y + bh + my)
    info = CropInfo(
        True, "ok", (x0, y0, x1 - x0, y1 - y0), area_frac, _paper_angle(cast(NDArray[np.int32], c))
    )
    return gray[y0:y1, x0:x1], info


def estimate_skew(gray: Gray) -> float:
    """Estimate skew angle in degrees (clamped to +-15) from dark foreground pixels."""
    _, fg = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    coords = cv2.findNonZero(fg)
    if coords is None or len(coords) < 10:
        return 0.0
    return _normalise_angle(float(cv2.minAreaRect(coords)[-1]))


def deskew(gray: Gray, angle: float | None = None) -> Gray:
    """Rotate the image to remove skew (white fill); estimate the angle if not given."""
    angle = estimate_skew(gray) if angle is None else angle
    if abs(angle) < 0.1:
        return gray
    h, w = gray.shape
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    out = cv2.warpAffine(
        gray, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT, borderValue=255
    )
    return cast(Gray, out)


def binarize(gray: Gray) -> Gray:
    """Adaptive Gaussian threshold; output contains only 0 and 255."""
    out = cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 15
    )
    return cast(Gray, out)


def upscale_if_small(gray: Gray, min_height: int = 2000) -> Gray:
    """Upscale (cubic) so the image height is at least `min_height`."""
    h, w = gray.shape
    if h >= min_height:
        return gray
    f = min_height / h
    out = cv2.resize(gray, (round(w * f), min_height), interpolation=cv2.INTER_CUBIC)
    return cast(Gray, out)


def preprocess_steps(img: Image.Image) -> list[Stage]:
    """Full pipeline, returning every intermediate stage (last one is the binarized image)."""
    rgb = to_rgb(img)
    original = cast(Gray, cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY))
    mask = paper_mask(rgb)
    cropped, info = crop_to_paper(rgb, mask)
    upscaled = upscale_if_small(cropped)
    angle = info.angle if (_USE_PAPER_ANGLE and info.angle is not None) else estimate_skew(upscaled)
    deskewed = deskew(upscaled, angle)
    crop_name = "cropped" if info.applied else f"cropped (skipped: {info.reason})"
    return [
        Stage("original_gray", original),
        Stage("paper mask", mask),
        Stage(crop_name, cropped),
        Stage("upscaled", upscaled),
        Stage(f"deskewed ({angle:+.1f}°)", deskewed),
        Stage("binarized", binarize(deskewed)),
    ]


def preprocess(img: Image.Image) -> Image.Image:
    """Full pipeline: grayscale -> crop -> upscale -> deskew -> binarize."""
    return Image.fromarray(preprocess_steps(img)[-1].image)
