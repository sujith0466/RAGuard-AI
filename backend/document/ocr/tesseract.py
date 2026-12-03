"""Tesseract OCR engine (`TesseractOCREngine`).

Integration hook for `pytesseract` and system tesseract binary.
"""

from typing import BinaryIO

from backend.document.schemas.errors import DocumentDomainException, DocumentErrorCode

from .base import OCREngine, OCRResult


class TesseractOCREngine(OCREngine):
    """Tesseract OCR engine implementation (`pytesseract`)."""

    @property
    def engine_name(self) -> str:
        return "tesseract"

    async def process(
        self, stream: BinaryIO, filename: str, timeout_seconds: float | None = None
    ) -> OCRResult:
        try:
            import asyncio
            import io

            from PIL import Image
            import pytesseract

            current_pos = stream.tell()
            stream.seek(0)
            img_bytes = stream.read()
            stream.seek(current_pos)

            import threading
            import time

            cancel_event = threading.Event()

            def _run_tesseract_sync() -> tuple[str, list[str], int, list[dict[str, int]]]:
                t_val = timeout_seconds if timeout_seconds is not None and timeout_seconds > 0 else 0
                deadline = (time.monotonic() + t_val) if t_val > 0 else None

                # Check if input is a PDF (PDF magic bytes `%PDF-`)
                if img_bytes.startswith(b"%PDF-"):
                    try:
                        import pypdfium2 as pdfium
                    except ImportError:
                        raise DocumentDomainException(
                            code=DocumentErrorCode.OCR_002,
                            message="PDF OCR requires `pypdfium2` for rasterization.",
                            detail={"engine": self.engine_name},
                        )

                    pdf = pdfium.PdfDocument(io.BytesIO(img_bytes))
                    all_text: list[str] = []
                    all_words: list[str] = []
                    page_spans: list[dict[str, int]] = []
                    cursor = 0
                    page_count = len(pdf)
                    try:
                        for page_idx, page in enumerate(pdf, start=1):
                            if cancel_event.is_set():
                                break
                            per_page_timeout = 0.0
                            if deadline is not None:
                                remaining = deadline - time.monotonic()
                                if remaining <= 0:
                                    raise TimeoutError(f"OCR total deadline exceeded at page {page_idx}")
                                per_page_timeout = max(0.1, remaining)
                            image = page.render(scale=2).to_pil()
                            try:
                                page_text = (pytesseract.image_to_string(image, timeout=per_page_timeout) or "").strip()
                                if page_text:
                                    if all_text:
                                        cursor += 2
                                    start_c = cursor
                                    end_c = start_c + len(page_text)
                                    page_spans.append({"page": page_idx, "start_char": start_c, "end_char": end_c})
                                    all_text.append(page_text)
                                    all_words.extend(page_text.split())
                                    cursor = end_c
                            finally:
                                image.close()
                    finally:
                        pdf.close()
                    return "\n\n".join(all_text), all_words, max(1, page_count), page_spans

                # Open image from in-memory bytes and run pytesseract with subprocess timeout
                img = Image.open(io.BytesIO(img_bytes))
                try:
                    # Pass timeout (in integer/float seconds) directly to pytesseract subprocess call
                    text_out = (pytesseract.image_to_string(img, timeout=t_val) or "").strip()
                    words_out = text_out.split()
                    spans = [{"page": 1, "start_char": 0, "end_char": len(text_out)}] if text_out else []
                    return text_out, words_out, 1, spans
                finally:
                    img.close()

            # Offload blocking image decode and subprocess execution to worker thread
            try:
                text, words, page_count, page_spans = await asyncio.to_thread(_run_tesseract_sync)
            except (TimeoutError, asyncio.CancelledError):
                cancel_event.set()
                raise

            return OCRResult(
                text=text.strip(),
                page_count=page_count,
                word_count=len(words),
                confidence=0.85 if words else 0.0,
                engine_used=self.engine_name,
                metadata={"page_spans": page_spans} if page_spans else {},
            )
        except asyncio.CancelledError:
            # Re-raise cancellation cleanly without masking as generic OCR error
            raise
        except ImportError:
            raise DocumentDomainException(
                code=DocumentErrorCode.OCR_002,
                message="Tesseract OCR engine is not available (`pytesseract` / `Pillow` not installed).",
                detail={"engine": self.engine_name},
            )
        except RuntimeError as e:
            # pytesseract raises RuntimeError('Tesseract process timeout') when timeout expires
            if "timeout" in str(e).lower():
                raise DocumentDomainException(
                    code=DocumentErrorCode.OCR_TIMEOUT,
                    message=f"Tesseract OCR processing timed out after {timeout_seconds} seconds: {e}",
                    detail={"filename": filename, "timeout_seconds": timeout_seconds, "engine": self.engine_name},
                ) from e
            raise DocumentDomainException(
                code=DocumentErrorCode.OCR_001,
                message=f"Tesseract OCR processing failed: {e}",
                detail={"filename": filename, "error": str(e)},
            ) from e
        except DocumentDomainException:
            raise
        except Exception as e:
            if "timeout" in str(e).lower():
                raise DocumentDomainException(
                    code=DocumentErrorCode.OCR_TIMEOUT,
                    message=f"Tesseract OCR processing timed out: {e}",
                    detail={"filename": filename, "timeout_seconds": timeout_seconds, "engine": self.engine_name},
                ) from e
            raise DocumentDomainException(
                code=DocumentErrorCode.OCR_001,
                message=f"Tesseract OCR processing failed: {e}",
                detail={"filename": filename, "error": str(e)},
            ) from e
