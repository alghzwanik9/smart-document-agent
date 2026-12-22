"""OCR for scanned PDF pages: a deterministic clean-up of the picture, Tesseract, and an optional local vision model for
the pages Tesseract is not sure about."""
from __future__ import annotations

import io
import logging
import re
from typing import TYPE_CHECKING, Callable

import numpy as np

from document_processing import OcrPage, OcrResult, ProcessingError, ocr_result

if TYPE_CHECKING:
    from PIL import Image

log = logging.getLogger("document_processing.ocr")

VLM_FALLBACK_BELOW = 0.80       # a page read with less confidence than this goes to the vision model, when there is one
MAX_SKEW_DEGREES = 5.0          # a scan crooked by more than this is not straightened
SKEW_STEP_DEGREES = 0.5         # ... and the angle is found to this precision
MIN_DESKEW_DEGREES = 0.5        # a page this straight is left alone
SKEW_PROBE_WIDTH = 800          # the angle is searched on a copy this wide, not on the full page
DENOISE_SIZE = 3                # median filter window: removes specks and keeps strokes
_BIDI_MARKS = re.compile(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def _clean_word(raw: object) -> str:
    return _BIDI_MARKS.sub("", str(raw)).strip()


class OcrUnavailable(ProcessingError):
    pass


# ---------------------------------------------------------------------- the picture
def preprocess(image: "Image.Image") -> "Image.Image":
    """Grayscale, denoise, straighten and threshold a page. Same input, same output: no randomness, no model."""
    from PIL import Image, ImageFilter, ImageOps

    gray = ImageOps.grayscale(image).filter(ImageFilter.MedianFilter(DENOISE_SIZE))
    gray = ImageOps.autocontrast(gray, cutoff=1)
    angle = skew_angle(gray)
    if abs(angle) >= MIN_DESKEW_DEGREES:
        gray = gray.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=255)
    return _binarize(gray)


def skew_angle(gray: "Image.Image") -> float:
    """The rotation (degrees, counter-clockwise, as `Image.rotate` takes it) that makes the lines of text most level:
    the one for which the rows of ink are most unevenly filled. 0.0 for a page with no ink or no clear lines."""
    from PIL import Image

    width, height = gray.size
    if width > SKEW_PROBE_WIDTH:
        gray = gray.resize((SKEW_PROBE_WIDTH, max(1, round(height * SKEW_PROBE_WIDTH / width))))
    pixels = np.asarray(gray)
    ink = Image.fromarray(((pixels <= _otsu(pixels)) * 255).astype(np.uint8), "L")
    steps = int(MAX_SKEW_DEGREES / SKEW_STEP_DEGREES)
    candidates = sorted((k * SKEW_STEP_DEGREES for k in range(-steps, steps + 1)), key=abs)    # the straightest wins a tie
    best_angle, best_score = 0.0, -1.0
    for angle in candidates:
        rows = np.asarray(ink.rotate(angle, resample=Image.Resampling.NEAREST), dtype=np.float64).sum(axis=1)
        score = float(rows.var())
        if score > best_score + 1e-9:
            best_angle, best_score = angle, score
    return best_angle


def _otsu(pixels: np.ndarray) -> int:
    """The gray level that best separates ink from paper (Otsu's method)."""
    histogram = np.bincount(pixels.ravel(), minlength=256).astype(np.float64)
    levels = np.arange(256, dtype=np.float64)
    background = np.cumsum(histogram)
    foreground = pixels.size - background
    background_sum = np.cumsum(histogram * levels)
    mean_background = background_sum / np.maximum(background, 1.0)
    mean_foreground = (background_sum[-1] - background_sum) / np.maximum(foreground, 1.0)
    between = background * foreground * (mean_background - mean_foreground) ** 2
    between[(background == 0) | (foreground == 0)] = 0.0
    return int(np.argmax(between))


def _binarize(gray: "Image.Image") -> "Image.Image":
    from PIL import Image

    pixels = np.asarray(gray)
    return Image.fromarray(((pixels > _otsu(pixels)) * 255).astype(np.uint8), "L")


# ---------------------------------------------------------------------- Tesseract
def read_tesseract_data(data: dict) -> OcrResult:
    """The text of a page and its confidence from the words Tesseract found (`image_to_data` output). Words with no
    text or a confidence of -1 are layout boxes, not words. A page with no word at all is 0.0: nothing was read."""
    lines: dict[tuple, list[str]] = {}
    scores: list[float] = []
    columns = zip(data["text"], data["conf"], data["block_num"], data["par_num"], data["line_num"])
    for text, conf, block, paragraph, line in columns:
        word = _clean_word(text)
        try:
            score = float(conf)
        except (TypeError, ValueError):
            continue
        if not word or score < 0:
            continue
        lines.setdefault((block, paragraph, line), []).append(word)
        scores.append(score)
    if not scores:
        return OcrResult(text="", confidence=0.0)
    text = ""
    previous: tuple | None = None
    for key, words in lines.items():
        if previous is not None:
            text += "\n\n" if key[:2] != previous[:2] else "\n"
        text += " ".join(words)
        previous = key
    return OcrResult(text=text.strip(), confidence=min(1.0, max(0.0, sum(scores) / len(scores) / 100.0)))


def _cluster_positions(positions: list[int], gap: int = 6) -> list[int]:
    groups: list[list[int]] = []
    for pos in sorted(positions):
        if not groups or pos - groups[-1][-1] > gap:
            groups.append([pos])
        else:
            groups[-1].append(pos)
    return [int(round(sum(group) / len(group))) for group in groups]


def _has_long_run(line: np.ndarray, min_length: int) -> bool:
    padded = np.concatenate(([False], line, [False]))
    starts = np.where(padded[1:] & ~padded[:-1])[0]
    ends = np.where(~padded[1:] & padded[:-1])[0]
    return bool(np.any((ends - starts) >= min_length))


def _detect_table_grid(ink: np.ndarray) -> tuple[list[int], list[int], list[int], list[int]]:
    """Finds continuous vertical and horizontal ruling lines of a grid table."""
    height, width = ink.shape
    min_v = max(60, height // 10)
    min_h = max(80, width // 4)
    v_raw = [int(x) for x in np.where(ink.mean(axis=0) > 0.08)[0] if _has_long_run(ink[:, x], min_v)]
    h_raw = [int(y) for y in np.where(ink.mean(axis=1) > 0.15)[0] if _has_long_run(ink[y], min_h)]
    return _cluster_positions(v_raw), _cluster_positions(h_raw), v_raw, h_raw


def _unfiltered_binary(image: "Image.Image") -> "Image.Image":
    """Grayscale, deskew and Otsu threshold without median filtering, preserving thin table digits and strokes."""
    from PIL import Image, ImageOps

    gray = ImageOps.autocontrast(ImageOps.grayscale(image), cutoff=1)
    angle = skew_angle(gray)
    if abs(angle) >= MIN_DESKEW_DEGREES:
        gray = gray.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=255)
    return _binarize(gray)


def _read_ruled_table(raw_image: "Image.Image", languages: str) -> OcrResult | None:
    """Reads a scanned page that holds a ruled grid table by stripping grid borders (which blind Tesseract's layout
    segmenter) and reconstructing pipe-delimited rows from the detected cell coordinates."""
    import pytesseract
    from PIL import Image

    sharp_bw = _unfiltered_binary(raw_image)
    pixels = np.asarray(sharp_bw)
    ink = pixels == 0
    col_xs, row_ys, v_raw, h_raw = _detect_table_grid(ink)
    if len(col_xs) < 3 or len(row_ys) < 3:
        return None

    height, width = pixels.shape
    clean = pixels.copy()
    for y in h_raw:
        clean[max(0, y - 2):min(height, y + 3), :] = 255
    for x in v_raw:
        clean[:, max(0, x - 2):min(width, x + 3)] = 255

    n_rows, n_cols = len(row_ys) - 1, len(col_xs) - 1
    grid = [["" for _ in range(n_cols)] for _ in range(n_rows)]
    scores: list[float] = []
    top_lines: dict[tuple, list[str]] = {}
    bottom_lines: dict[tuple, list[str]] = {}

    full_data = pytesseract.image_to_data(
        Image.fromarray(clean, "L"), lang=languages, config="--psm 6", output_type=pytesseract.Output.DICT
    )
    for i, raw_text in enumerate(full_data["text"]):
        word = _clean_word(raw_text)
        try:
            score = float(full_data["conf"][i])
        except (TypeError, ValueError):
            continue
        if not word or score < 0:
            continue
        yc = int(full_data["top"][i]) + int(full_data["height"][i]) / 2.0
        xc = int(full_data["left"][i]) + int(full_data["width"][i]) / 2.0
        key = (full_data["block_num"][i], full_data["par_num"][i], full_data["line_num"][i])
        if yc < row_ys[0] - 4:
            top_lines.setdefault(key, []).append(word)
            scores.append(score)
        elif yc > row_ys[-1] + 4:
            bottom_lines.setdefault(key, []).append(word)
            scores.append(score)
        elif col_xs[0] <= xc <= col_xs[-1]:
            c = min(n_cols - 1, max(0, sum(1 for bx in col_xs[1:-1] if xc > bx)))
            r = min(range(n_rows), key=lambda idx: abs(yc - (row_ys[idx] + row_ys[idx + 1]) / 2.0))
            grid[r][c] = f"{grid[r][c]} {word}".strip()
            scores.append(score)

    # Re-read narrow structured columns (IDs and numbers) in isolated strips so RTL Arabic never garbles edge digits.
    table_width = max(1, col_xs[-1] - col_xs[0])
    y_top, y_bot = row_ys[0], row_ys[-1]
    for c in range(n_cols):
        if (col_xs[c + 1] - col_xs[c]) > table_width * 0.30 or (col_xs[c + 1] - col_xs[c]) <= 8:
            continue
        strip = np.pad(clean[y_top:y_bot, col_xs[c] + 3:col_xs[c + 1] - 3], ((16, 16), (24, 24)), constant_values=255)
        col_data = pytesseract.image_to_data(
            Image.fromarray(strip, "L"), lang=languages, config="--psm 6", output_type=pytesseract.Output.DICT
        )
        col_cells: dict[int, list[str]] = {}
        for i, raw_text in enumerate(col_data["text"]):
            word = _clean_word(raw_text)
            try:
                score = float(col_data["conf"][i])
            except (TypeError, ValueError):
                continue
            if not word or score < 0:
                continue
            yc = int(col_data["top"][i]) + int(col_data["height"][i]) / 2.0 - 16 + y_top
            r = min(range(n_rows), key=lambda idx: abs(yc - (row_ys[idx] + row_ys[idx + 1]) / 2.0))
            col_cells.setdefault(r, []).append(word)
            scores.append(score)
        for r in range(1, n_rows):
            if col_cells.get(r):
                grid[r][c] = " ".join(col_cells[r])
        if col_cells.get(0) and not grid[0][c]:
            grid[0][c] = " ".join(col_cells[0])

    parts: list[str] = []
    if top_lines:
        parts.append("\n".join(" ".join(words) for words in top_lines.values()))
    table_rows = [" | ".join(row) for row in grid if any(cell.strip() for cell in row)]
    if table_rows:
        parts.append("\n".join(table_rows))
    if bottom_lines:
        parts.append("\n".join(" ".join(words) for words in bottom_lines.values()))
    if not scores:
        return OcrResult(text="", confidence=0.0)
    confidence = min(1.0, max(0.0, sum(scores) / len(scores) / 100.0))
    return OcrResult(text="\n".join(parts).strip(), confidence=confidence)


def make_ocr(languages: str) -> OcrPage:
    """A function that reads one page image. Tesseract is looked up on first use, not at startup,
    so the service runs (and reads digital files) on a machine without it."""

    def ocr_page(png: bytes) -> OcrResult:
        import pytesseract
        from PIL import Image

        raw = Image.open(io.BytesIO(png))
        prepared = preprocess(raw)
        col_xs, row_ys, _, _ = _detect_table_grid(np.asarray(prepared) == 0)
        try:
            if len(col_xs) >= 3 and len(row_ys) >= 3:
                ruled = _read_ruled_table(raw, languages)
                if ruled is not None and ruled.text:
                    return ruled
            data = pytesseract.image_to_data(prepared, lang=languages, output_type=pytesseract.Output.DICT)
        except pytesseract.TesseractNotFoundError as exc:
            raise OcrUnavailable("Tesseract is not installed, so scanned pages cannot be read") from exc
        except pytesseract.TesseractError as exc:
            raise OcrUnavailable(f"Tesseract could not read the page (language pack {languages} installed?)") from exc
        return read_tesseract_data(data)

    return ocr_page


# ---------------------------------------------------------------------- the vision model
def with_vlm_fallback(ocr_page: OcrPage, read_with_vlm: Callable[[bytes], str],
                      threshold: float = VLM_FALLBACK_BELOW) -> OcrPage:
    """`ocr_page`, except that a page read with a confidence below `threshold` is read again by the vision model.
    A reader that gives no confidence is trusted as it is; when the vision model fails or says nothing, the Tesseract
    text is kept, so a page is never lost to the fallback."""

    def read(png: bytes) -> OcrResult:
        result = ocr_result(ocr_page(png))
        if result.confidence is None or result.confidence >= threshold:
            return result
        try:
            text = read_with_vlm(png).strip()
        except ProcessingError as exc:
            log.warning("Vision model could not read a page (OCR confidence %.2f): %s", result.confidence, exc)
            return result
        if not text:
            return result
        log.info("A page read with OCR confidence %.2f was read again by the vision model", result.confidence)
        return OcrResult(text=text, confidence=None, source="vlm")

    return read
