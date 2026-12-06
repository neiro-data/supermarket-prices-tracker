import cv2
import numpy as np
from PIL import Image, ImageDraw

from price_tracker.ingest.preprocess import (
    Gray,
    binarize,
    crop_to_paper,
    estimate_skew,
    preprocess,
    to_rgb,
    upscale_if_small,
)


def _bar(angle: float) -> Image.Image:
    img = Image.new("L", (600, 600), 255)
    bar = Image.new("L", (400, 20), 0)
    rotated = bar.rotate(angle, expand=True, fillcolor=255)
    img.paste(rotated, (100, 250))
    return img


def test_estimate_skew_recovers_rotation() -> None:
    gray = np.asarray(_bar(7.0), dtype=np.uint8)
    # PIL rotates counter-clockwise; the estimate must be within 1 degree in magnitude.
    assert abs(abs(estimate_skew(gray)) - 7.0) < 1.0


def test_estimate_skew_blank_is_zero() -> None:
    assert estimate_skew(np.full((100, 100), 255, dtype=np.uint8)) == 0.0


def test_binarize_only_black_and_white() -> None:
    img = Image.new("L", (100, 100), 200)
    ImageDraw.Draw(img).rectangle((20, 20, 60, 60), fill=30)
    out = binarize(np.asarray(img, dtype=np.uint8))
    assert set(np.unique(out)) <= {0, 255}


def test_upscale_if_small() -> None:
    small = np.zeros((500, 300), dtype=np.uint8)
    assert upscale_if_small(small).shape[0] == 2000
    big = np.zeros((2500, 300), dtype=np.uint8)
    assert upscale_if_small(big).shape == big.shape


def test_preprocess_returns_binary_image() -> None:
    out = preprocess(_bar(3.0).convert("RGB"))
    assert set(np.unique(np.asarray(out))) <= {0, 255}


def test_preprocess_steps_stages_and_equality() -> None:
    from price_tracker.ingest.preprocess import preprocess_steps

    img = _bar(7.0)
    steps = preprocess_steps(img)
    assert len(steps) == 6
    names = [s.name for s in steps]
    assert names[0] == "original_gray"
    assert names[1] == "paper mask"
    assert names[2].startswith("cropped")
    assert names[3] == "upscaled"
    assert names[4].startswith("deskewed (")
    assert names[5] == "binarized"
    assert np.array_equal(steps[-1].image, np.asarray(preprocess(img)))


_BG = (120, 80, 40)


def _receipt_on_table(
    w: int = 1000,
    h: int = 1200,
    rect: tuple[int, int, int, int] = (200, 150, 800, 1050),
    angle: float = 0.0,
) -> Image.Image:
    rng = np.random.default_rng(0)
    noise = rng.integers(-30, 31, size=(h, w, 3))
    bg = np.clip(np.array(_BG) + noise, 0, 255).astype(np.uint8)
    img = Image.fromarray(bg)
    x0, y0, x1, y1 = rect
    paper = Image.new("RGB", (x1 - x0, y1 - y0), (245, 245, 245))
    d = ImageDraw.Draw(paper)
    for i in range(10):
        y = 30 + i * 80
        d.rectangle((30, y, paper.width - 30, y + 12), fill=(20, 20, 20))
    if angle:
        mask = Image.new("L", paper.size, 255).rotate(angle, expand=True)
        paper = paper.rotate(angle, expand=True, fillcolor=_BG)
        cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
        img.paste(paper, (cx - paper.width // 2, cy - paper.height // 2), mask)
    else:
        img.paste(paper, (x0, y0))
    return img


def test_crop_to_paper_finds_rectangle() -> None:
    img = _receipt_on_table()
    out, info = crop_to_paper(to_rgb(img))
    assert info.applied and info.reason == "ok" and info.bbox is not None
    x, y, bw, bh = info.bbox
    for got, want, dim in (
        (x, 200, 1000),
        (y, 150, 1200),
        (x + bw, 800, 1000),
        (y + bh, 1050, 1200),
    ):
        assert abs(got - want) <= 0.02 * dim
    assert 0.15 < info.area_frac < 0.97
    assert out.shape == (bh, bw)
    assert (out[0, :] == 255).all() and (out[:, 0] == 255).all()


def test_crop_to_paper_full_white_not_applied() -> None:
    img = Image.new("RGB", (600, 800), "white")
    out, info = crop_to_paper(to_rgb(img))
    assert info.applied is False and info.reason == "covers frame"
    assert np.array_equal(out, np.asarray(img.convert("L")))


def test_crop_to_paper_no_bright_region() -> None:
    rng = np.random.default_rng(1)
    arr = np.clip(np.array((30, 60, 120)) + rng.integers(-10, 11, (400, 300, 3)), 0, 255)
    img = Image.fromarray(arr.astype(np.uint8))
    out, info = crop_to_paper(to_rgb(img))
    assert info.applied is False
    assert info.reason in {"no paper found", "paper too small"}
    assert np.array_equal(out, cv2.cvtColor(to_rgb(img), cv2.COLOR_RGB2GRAY))


def test_paper_angle_small_rotation() -> None:
    _, info = crop_to_paper(to_rgb(_receipt_on_table(angle=5.0)))
    assert info.applied and info.angle is not None
    assert abs(abs(info.angle) - 5) < 1.5


def test_preprocess_cropped_photo_binary_and_tall() -> None:
    from price_tracker.ingest.preprocess import preprocess_steps

    img = _receipt_on_table()
    out: Gray = np.asarray(preprocess(img))
    assert set(np.unique(out)) <= {0, 255}
    assert out.shape[0] >= 2000
    assert preprocess_steps(img)[2].name == "cropped"
