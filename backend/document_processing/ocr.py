"""OCR for scanned PDF pages: a deterministic clean-up of the picture, Tesseract, and an optional local vision model for
the pages Tesseract is not sure about."""
from __future__ import annotations

import io
import logging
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
        word = str(text).strip()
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


def make_ocr(languages: str) -> OcrPage:
    """A function that reads one page image. Tesseract is looked up on first use, not at startup,
    so the service runs (and reads digital files) on a machine without it."""

    def ocr_page(png: bytes) -> OcrResult:
        import pytesseract
        from PIL import Image

        prepared = preprocess(Image.open(io.BytesIO(png)))
        try:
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
