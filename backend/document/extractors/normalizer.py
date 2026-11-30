"""Unicode normalization, language detection, and line break sanitization (`normalizer.py`).

Enforces NFC Unicode form (`ADR-005`), consistent `\\n` line breaks, strips unparseable control characters,
and detects document primary language.
"""

import re
from typing import Any
import unicodedata

import structlog

# Optional dependency handling for langdetect
try:
    from langdetect import detect
    from langdetect.lang_detect_exception import LangDetectException
    LANGDETECT_AVAILABLE = True
except ImportError:
    LANGDETECT_AVAILABLE = False

logger = structlog.get_logger(__name__)

# Control characters except standard whitespace (\n, \r, \t)
CONTROL_CHAR_PATTERN = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def normalize_text(text: str) -> str:
    """Normalize extracted document text (`NFC` form, line breaks, control characters).

    Args:
        text: Raw text extracted from document.

    Returns:
        Clean, NFC-normalized UTF-8 text string.
    """
    if not text:
        return ""

    # 1. Normalize line breaks (\r\n and \r -> \n)
    text = text.replace("\r\n", "\n").replace("\r", "\n")

    # 2. Strip control characters except newline and tab
    text = CONTROL_CHAR_PATTERN.sub("", text)

    # 3. Unicode NFC Normalization (canonical decomposition followed by canonical composition)
    text = unicodedata.normalize("NFC", text)

    # 4. Collapse excessive blank lines (>2 consecutive newlines -> 2 newlines)
    text = re.sub(r"\n{3,}", "\n\n", text)

    return text.strip()


def align_page_spans_to_normalized_text(
    raw_text: str,
    clean_text: str,
    raw_spans: list[dict[str, Any]] | None,
) -> list[dict[str, int]]:
    """Re-align raw extraction page_spans to normalized clean_text offsets monotonically."""
    if not raw_text or not clean_text or not isinstance(raw_spans, list):
        return []

    aligned_spans: list[dict[str, int]] = []
    norm_cursor = 0
    for sp in raw_spans:
        if not isinstance(sp, dict) or "page" not in sp:
            continue
        s_idx = max(0, int(sp.get("start_char", 0)))
        e_idx = min(len(raw_text), int(sp.get("end_char", 0)))
        if e_idx <= s_idx:
            continue
        norm_page = normalize_text(raw_text[s_idx:e_idx])
        if not norm_page:
            continue
        pos = clean_text.find(norm_page, norm_cursor)
        if pos != -1:
            end_pos = pos + len(norm_page)
            aligned_spans.append({
                "page": int(sp["page"]),
                "start_char": pos,
                "end_char": end_pos,
            })
            norm_cursor = end_pos
    return aligned_spans


def detect_language(text: str) -> str:
    """Detect the primary language of the text.

    Args:
        text: Normalized document text.

    Returns:
        ISO 639-1 language code (e.g., 'en', 'fr') or 'unknown'.
    """
    if not text.strip():
        return "unknown"

    if not LANGDETECT_AVAILABLE:
        logger.warning("langdetect not installed, defaulting to 'unknown'")
        return "unknown"

    try:
        # Detect on the first 10,000 chars to save time
        return detect(text[:10000])
    except LangDetectException as e:
        logger.warning("Language detection failed", error=str(e))
        return "unknown"
