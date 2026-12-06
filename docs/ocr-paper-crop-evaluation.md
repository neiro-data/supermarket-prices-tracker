# Evaluation protocol: OCR paper crop

Run this when `data/inbox/` holds a larger set of real receipt photos (target: 30+).
It decides two open questions from `feat-ocr-paper-crop`:

1. Does the paper crop improve OCR and parsing, and where does it fail?
2. Which skew source is better: text (`_USE_PAPER_ANGLE = False`) or paper `minAreaRect` (`True`)?

Photos stay in `data/inbox/` (gitignored). Never commit them.

## Dataset
- Tag each photo (in a local `data/inbox/labels.csv`, also gitignored) with:
  `file, chain, background` (`dark`, `light`, `white`, `mixed`), `condition`
  (`flat`, `folded`, `angled`, `shadow`, `glare`), and `kind` (`photo`, `scan`).
- For ground truth, hand-write the expected item count and total for each photo
  (`n_items`, `total_cents`). 10 photos are enough for the parsing metrics.
- Report every metric overall and per `background` and `condition` group.
  Groups with fewer than 5 photos are listed but not judged.

## Variants (A/B on the same photos)
| Id | Crop | Skew source |
|----|------|-------------|
| V0 | off (baseline: `crop_to_paper` bypassed) | text |
| V1 | on | text (current default) |
| V2 | on | paper `minAreaRect` |

## Metrics
All metrics are computed per photo, then averaged (mean and 10th percentile).

| Metric | Definition | Source |
|--------|------------|--------|
| M1 crop rate | share of photos with `info.applied` | `crop_to_paper` |
| M2 area sanity | share of applied crops with `0.15 < area_frac < 0.97` | `CropInfo` |
| M3 crop correctness | share of applied crops a human judges "paper fully inside, no large background" (view `cropped` stage in `ptrack debug`) | manual, binary |
| M4 OCR confidence | mean tesseract word confidence (words with conf ≥ 0 and non-empty text) | `image_to_data` |
| M5 word count | number of recognised words | `image_to_data` |
| M6 item recall | parsed items matching ground truth / `n_items` | parser output |
| M7 total match | share of photos where the parsed total equals `total_cents` | parser output |
| M8 runtime | preprocessing wall time per photo (ms) | `time.perf_counter` |

## Decision thresholds
Keep the crop on by default only if **all** hold (V1 vs V0):
- M3 ≥ 90 %, and M1 ≥ 80 % on `kind = photo`.
- Mean M4 does not drop; mean M6 and M7 do not drop (no regression in any group with ≥ 5 photos).
- Mean M4 gain ≥ +3 points **or** M6 gain ≥ +5 points on photos with `background` in `dark`/`mixed`.
- No single photo loses more than 15 points of M4 (list outliers and inspect them).
- M8 increase ≤ 150 ms per photo.

Switch the skew source to paper angle (V2 over V1) only if:
- Mean M4 gain ≥ +2 points and M6 does not drop, with the gain present in ≥ 60 % of photos
  (paired comparison, not just the mean).
- It does not lose on `folded` or `angled` photos.
- Otherwise keep V1 and remove `_USE_PAPER_ANGLE` if V2 never wins.

## Failure triage
For each photo with M3 = fail or an M4 drop > 15 points, record the cause:
`light background`, `shadow splits paper`, `glare`, `folded or perspective`, `other`.
Follow-ups by cause:
- `light background` -> edge-based paper detection.
- `folded or perspective` -> perspective warp (four-point transform).
- `shadow splits paper` -> tune `_PAPER_MIN_VAL` / close kernel, only with evidence.

## Procedure
1. Fill `labels.csv` and the ground truth.
2. Add a script (outside `src/`, e.g. `scripts/eval_crop.py`) that runs V0, V1, V2 per photo
   and writes one CSV row per photo and variant with M1-M8.
3. Review M3 manually with `uv run ptrack debug data/inbox/<img> --open`.
4. Summarise per-group tables, apply the thresholds, and record the decision plus the
   dataset size in `claude_interaction_steps.md`.

## Baseline (3 photos, 2026-12-06)
Mean M4, text skew (V1): 73.8, 78.3, 77.1. Paper angle (V2): 73.8, 76.4, 86.0.
Too few photos to decide; this protocol replaces that comparison.
