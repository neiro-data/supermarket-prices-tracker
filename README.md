# price-tracker

Supermarket receipt ingestion, parsing, product matching and price analytics.
Everything runs locally: receipts (PDF or photo) go in, a SQLite database comes out,
and DuckDB, reports and a Streamlit dashboard read from it.

## Resume

- **Stack:** Python 3.12, uv, typer, SQLite (storage) + DuckDB (analytics), pypdfium2,
  Tesseract via pytesseract, OpenCV, rapidfuzz, polars, plotly, Streamlit, httpx (optional
  Open Food Facts lookups).
- **Entry point:** `src/price_tracker/cli.py` → the `ptrack` command.
- **Data:** under `data/` (git-ignored): `inbox/`, `archive/`, `prices.db`.
- **Rules:** money is stored as integer cents; SQL is ANSI with `?` parameters only;
  tests run offline.

## Setup

```bash
brew install tesseract tesseract-lang   # OCR for photos and scanned PDFs
uv sync
cp .env.example .env                    # optional: DB path, data dir, tesseract path
uv run ptrack init                      # create data dirs, run migrations, seed chains and categories
```

## Workflow

1. Drop receipts into `data/inbox/`.
2. `ptrack ingest` — extract text and store each file once.
3. `ptrack review list` / `review show` / `review accept` — check and correct parsed receipts
   (`ptrack review edit` does it in a browser window).
4. `ptrack match run`, then `ptrack match review` — map chain products to canonical products.
5. `ptrack report …` or `ptrack dashboard` — spending and price analytics.
6. Optional: `ptrack enrich run` — add Open Food Facts data for products that have an EAN.

Where a receipt prints article numbers, they help link slightly different spellings of a
name within one chain (never on the number alone). Unmapped products get a provisional base
quantity and price per base unit (`price_base_unit` in `v_line_effective`); price reports
still include mapped products only.

All `review` edits go through one service (`src/price_tracker/review/service.py`). Renaming an
item keeps its article number. `review set --store-city` never edits a store that other receipts
use: the receipt gets another store, or the command fails if the database cannot hold a separate
copy (same chain, street and postal code).

`review edit` serves a window on `127.0.0.1` (port 8502) and opens it in the browser: the receipt
image (or what the OCR saw) on the left, the editable header and lines on the right. Without an ID
it steps through all `needs_review` receipts. It edits the stored table and never re-parses or
changes the raw OCR text. **Save** keeps the status, **Save & accept** also confirms the receipt
(only if the checks pass; the sum of the lines may differ from
the total by 1 cent), **Discard** drops unsaved edits. End with **Close** in the
window (it asks first if edits are unsaved) or Ctrl+C in the terminal; both print what was saved.
Retyping a line to `item` links no product unless you type a product name.

## Commands

| Command | Purpose |
| --- | --- |
| `init` | Create data dirs, apply migrations, seed categories and chains |
| `ingest [PATHS] [--force] [--dry-run]` | Extract text from receipts and store each new file once |
| `debug PATH [--out DIR] [--open] [--text] [--no-clean]` | HTML report of preprocessing stages, OCR boxes, raw text, line trace and parsed lines (no DB writes) |
| `dashboard [--port]` | Serve the read-only Streamlit dashboard |
| `db status` | List applied migrations |
| `review list/show/set/line/add-line/delete-line/accept/reparse` | Review and correct parsed receipts |
| `review edit [RECEIPT_ID] [--port]` | Correct receipts next to their image in a local window |
| `categories list/add/reseed` | Manage the category taxonomy (German, English, Portuguese names) |
| `canonical list/add/rename/set-category/merge` | Manage canonical products (English name, `--name-de`, `--name-pt`) |
| `products list/set-ean/set-category/set-pack` | Inspect and edit chain products |
| `alias list/add/delete` | Manage alias rules |
| `match run/review` | Auto-match by alias rules and EAN; interactive review |
| `report spend/habits/top/prices/cheapest` | Spending and price reports (table, CSV or HTML) |
| `enrich run [--limit]` / `enrich show EAN` | Open Food Facts lookup (network); fills missing pack size, suggests a name |
| `eval draft PATHS [--force]` / `eval run [--ocr] [--summary]` | Measure parser accuracy against hand-verified receipts (see Testing) |

Run `uv run ptrack <command> --help` for all options.

## Product names

A canonical product has one English name (unique) and two optional translations, German and
Portuguese. The translations are shown in `canonical list` and also help `match review` suggest
the product; accents are ignored when comparing. Categories have names in all three
languages and an English slug (`vegetables`, `bread-small`); commands and prompts take the slug, see
`ptrack categories list`. After an update, run `ptrack init` once to convert older German slugs.

- `match review` asks for the English name first, then the translations. The receipt name is the
  default for the language of the chain's country; enter `-` to leave that translation empty.
- `ptrack canonical add "Potatoes" --unit kg --name-de Kartoffeln --name-pt Batatas`

To fix a name that is not in English, find its id with `ptrack canonical list`, then rename it,
or merge it into an existing product (missing translations are taken over from the source):

```bash
ptrack canonical rename ID "Potatoes" --name-de Kartoffeln   # only the given names change
ptrack canonical rename ID --name-pt ""                      # clear a translation
ptrack canonical merge SRC_ID TARGET_ID
```

Receipt abbreviations, German and Portuguese, are expanded from
`src/price_tracker/data/abbreviations.toml`. The Portuguese ones are not yet verified against
real receipts.

## Debugging OCR

`uv run ptrack debug receipt.jpg --open` writes an HTML report (preprocessing stages, OCR boxes, raw text, line trace, parsed lines) without touching the DB.
Output goes to `data/debug/<stem>-<timestamp>/` unless `--out` is given.
Photos are first cropped to the receipt paper (bright, low-saturation region). If no paper is found, or the paper fills the frame (scans, PDF pages), the stage shows `cropped (skipped: <reason>)` and the image is left unchanged.
`--text file.txt` skips images/OCR and traces a plain-text receipt (handy for fixtures).
For OCR output (and `--text` input) the report shows a `cleaned` text stage next to `raw`, and the line trace lists which cleanup rules fired per line. The parser sees the cleaned text; `raw_text` in the DB is never changed and PDF text layers are not cleaned. `--no-clean` skips cleanup.
Box colours are confidence bands: green >= 80, amber 60-79, red < 60.
The parsed-lines table also shows `pack` (size read from the name), `per unit` (item price per kg, l or piece, with discounts not applied) and `note` (how a recovered value was obtained). `per unit` can also differ from the DB value when the canonical product's base unit or a stored pack size differs from what the name shows.

## Enrichment (Open Food Facts)

`enrich run` sends only the EAN (EAN-8/13, checksum validated) with the generic User-Agent
`price-tracker/0.1`. Results are cached in `product_ean` for 30 days. OFF quantity text
fills `pack_size` only where it is missing. Name suggestions are shown, never applied
automatically. Most receipts print article numbers, not EANs, so set EANs with
`ptrack products set-ean` where you know them.

## Adding a chain or country

1. Add a `[[chains]]` row in `src/price_tracker/data/chains.toml` (`code`, `name`,
   `country_code`, `parser_profile`, `detect_keywords`). Optional `detect_patterns` are regexes,
   matched against a whole normalised header line, used only when no keyword matches.
2. If the receipt layout is new, add a parser profile in `src/price_tracker/parsing/profiles/`
   (see `rewe.py`, `lidl.py`, `aldi.py`; `generic.py` is the fallback) and reference it
   by `parser_profile`. Import the new module in `profiles/__init__.py` so it registers.
   `ProfileOptions(weight_detail, qty_detail)` sets whether weight and quantity detail lines
   come `"after"` or `"before"` their item. The ALDI profile also splits the leading article
   number into `article_no` and warns when the `N Artikel` count differs from the parsed items.
   Setting `ProfileOptions.article_re` (ALDI only) turns on recovery of lost prices; a receipt
   with any recovered value is always marked `needs_review`, with the reason for each repair.
3. Run `uv run ptrack init` to seed the chain, then add fixtures and tests. Keep private
   receipts in the gitignored `tests/fixtures/local/` (`NAME.txt` + `NAME.expected.json`);
   `tests/parsing/test_local_fixtures.py` checks them and skips when the folder is empty.

## Testing

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy src && uv run pytest -q
```

Markers: `tesseract` (auto-skipped when the binary is missing) and `network`
(deselected by default; run with `uv run pytest -m network`).

### Parser accuracy

`ptrack eval` compares the parser with receipts you have checked by hand. Everything stays in
the gitignored data directory.

1. `uv run ptrack eval draft data/inbox/NAME.jpg` writes `data/eval/NAME.json` (what the parser
   read) and `data/eval/NAME.txt` (raw text).
2. Correct the JSON against the paper receipt, then set `"verified": true`. Money is in cents,
   quantities in thousandths. Keep `method` and `ocr_confidence`: they describe the saved text.
3. `uv run ptrack eval run` parses the saved text, which isolates the parser. `--ocr` re-reads
   the photo `data/inbox/NAME.*` instead (whole pipeline). `--summary` prints overall numbers
   only, without names or file names.

Only verified files are scored. A *silent error* is a receipt with status `parsed` whose total
or any line total is wrong; a missing or extra line counts as wrong. The target is 0. Exit code:
1 if there is a silent error, 2 if an input cannot be read.
