"""Apple Vision OCR — synchronous wrapper around VNRecognizeTextRequest."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from Foundation import NSURL  # pyright: ignore[reportAttributeAccessIssue]
from Quartz import CIImage  # pyright: ignore[reportAttributeAccessIssue]
from Vision import (
    VNImageRequestHandler,  # pyright: ignore[reportAttributeAccessIssue]
    VNRecognizeTextRequest,  # pyright: ignore[reportAttributeAccessIssue]
    VNRequestTextRecognitionLevelAccurate,  # pyright: ignore[reportAttributeAccessIssue]
    VNRequestTextRecognitionLevelFast,  # pyright: ignore[reportAttributeAccessIssue]
)


@dataclass
class TextBlock:
    text: str
    confidence: float
    # Bounding box in normalized image coordinates (0..1, origin bottom-left)
    bbox: tuple[float, float, float, float]  # (x, y, width, height)


def _load_image(path: str | Path) -> CIImage:
    p = str(Path(path).expanduser().resolve())
    url = NSURL.fileURLWithPath_(p)
    image = CIImage.imageWithContentsOfURL_(url)
    if image is None:
        raise RuntimeError(f"Could not read image: {p}")
    return image


def recognize_text(
    image_path: str | Path,
    languages: list[str] | None = None,
    fast: bool = False,
    use_language_correction: bool = True,
) -> list[TextBlock]:
    """Run Apple Vision OCR on an image file.

    Args:
        image_path: Path to image (PNG, JPEG, HEIC, PDF, etc. — anything CIImage reads).
        languages: Preferred languages, e.g. ["en-US", "pl-PL", "es-ES"]. Default: auto.
        fast: Use the faster (lower accuracy) recognition level.
        use_language_correction: Spell-correction pass on detected text.

    Returns:
        List of TextBlock in reading order (top-to-bottom).
    """
    image = _load_image(image_path)

    request = VNRecognizeTextRequest.alloc().init()
    level = (
        VNRequestTextRecognitionLevelFast if fast else VNRequestTextRecognitionLevelAccurate
    )
    request.setRecognitionLevel_(level)
    request.setUsesLanguageCorrection_(use_language_correction)
    if languages:
        request.setRecognitionLanguages_(languages)

    handler = VNImageRequestHandler.alloc().initWithCIImage_options_(image, {})
    success, error = handler.performRequests_error_([request], None)
    if not success:
        raise RuntimeError(f"Vision OCR failed: {error}")

    blocks: list[TextBlock] = []
    for observation in request.results() or []:
        candidates = observation.topCandidates_(1)
        if not candidates:
            continue
        candidate = candidates[0]
        bbox = observation.boundingBox()
        blocks.append(
            TextBlock(
                text=str(candidate.string()),
                confidence=float(candidate.confidence()),
                bbox=(
                    float(bbox.origin.x),
                    float(bbox.origin.y),
                    float(bbox.size.width),
                    float(bbox.size.height),
                ),
            )
        )

    # Sort top-to-bottom (Vision uses bottom-left origin, so higher y = higher on page)
    blocks.sort(key=lambda b: -b.bbox[1])
    return blocks


def supported_languages(fast: bool = False) -> list[str]:
    """Return the list of language codes supported by the current Vision build."""
    request = VNRecognizeTextRequest.alloc().init()
    level = (
        VNRequestTextRecognitionLevelFast if fast else VNRequestTextRecognitionLevelAccurate
    )
    request.setRecognitionLevel_(level)
    langs, _ = request.supportedRecognitionLanguagesAndReturnError_(None)
    return [str(l) for l in (langs or [])]
