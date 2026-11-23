"""Single-use, resource-limited parser child. Treat all document content as data."""

import hashlib
import io
import json
import logging
import os
import re
import stat
import sys
import unicodedata
from pathlib import Path
from typing import Any

from decisionflow.knowledge.errors import DocumentError
from decisionflow.knowledge.extraction_contracts import ExtractedText, Segment


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))
    if "\x00" in text:
        raise DocumentError("binary_text_document")
    return "\n".join(line.rstrip() for line in text.split("\n")).strip()


def extract_bytes(
    data: bytes, media_type: str, max_pages: int, max_characters: int
) -> ExtractedText:
    parts: list[str] = []
    segments: list[Segment] = []
    length = 0

    def append(text: str, *, page: int | None = None, heading: str | None = None) -> None:
        nonlocal length
        if not text:
            return
        start = length + (2 if parts else 0)
        if start + len(text) > max_characters:
            raise DocumentError("extracted_text_too_large")
        if len(segments) >= 1000:
            raise DocumentError("too_many_sections")
        parts.append(text)
        length = start + len(text)
        segments.append(Segment(start=start, end=length, page=page, heading=heading))

    page_count = None
    if media_type == "application/pdf":
        from pypdf import PdfReader

        try:
            reader = PdfReader(io.BytesIO(data), strict=True)
            if reader.is_encrypted:
                raise DocumentError("encrypted_pdf")
            page_count = len(reader.pages)
            if page_count == 0:
                raise DocumentError("empty_pdf")
            if page_count > max_pages:
                raise DocumentError("pdf_page_limit")
            for number, page in enumerate(reader.pages, 1):
                text = normalize(page.extract_text() or "")
                # No OCR: reject missing text on any page rather than silently losing pages.
                if not text:
                    raise DocumentError("pdf_page_without_text")
                append(text, page=number)
        except (DocumentError, MemoryError):
            raise
        except Exception:
            raise DocumentError("invalid_pdf") from None
    else:
        try:
            text = normalize(data.decode("utf-8-sig"))
        except UnicodeError:
            raise DocumentError("invalid_utf8") from None
        if media_type == "text/markdown":
            heading = None
            buffer: list[str] = []
            fence: str | None = None
            for line in text.split("\n"):
                marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
                if marker:
                    token = marker[1]
                    if fence is None:
                        fence = token
                    elif token[0] == fence[0] and len(token) >= len(fence):
                        fence = None
                match = re.match(r"^ {0,3}#{1,6}\s+(.+?)\s*#*\s*$", line) if fence is None else None
                if match:
                    append("\n".join(buffer).strip(), heading=heading)
                    buffer = []
                    heading = match[1][:200]
                buffer.append(line)
            append("\n".join(buffer).strip(), heading=heading)
        else:
            append(text)
    text = "\n\n".join(parts)
    if not text:
        raise DocumentError("empty_extracted_text")
    return ExtractedText(
        text=text,
        text_hash=hashlib.sha256(text.encode()).hexdigest(),
        segments=tuple(segments),
        page_count=page_count,
    )


def read_input(request: dict[str, Any]) -> bytes:
    descriptor = os.open(Path(request["path"]), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise DocumentError("invalid_staged_file")
        data = stream.read(request["max_bytes"] + 1)
    if len(data) > request["max_bytes"]:
        raise DocumentError("document_too_large")
    if (
        len(data) != request["size_bytes"]
        or hashlib.sha256(data).hexdigest() != request["content_hash"]
    ):
        raise DocumentError("staged_content_changed")
    return data


def main() -> None:
    logging.disable(logging.CRITICAL)
    response: dict[str, Any]
    try:
        request = json.loads(sys.stdin.buffer.read(8192))
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (request["memory_mb"] * 1024**2,) * 2)
        resource.setrlimit(resource.RLIMIT_CPU, (request["cpu_seconds"],) * 2)
        resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

        def audit(event: str, args: tuple[Any, ...]) -> None:
            if event.startswith("socket.") or event in ("subprocess.Popen", "os.system"):
                raise PermissionError("External execution unavailable in parser")

        sys.addaudithook(audit)
        data = read_input(request)
        extracted = extract_bytes(
            data, request["media_type"], request["max_pages"], request["max_characters"]
        )
        response = {"result": extracted.model_dump(mode="json")}
    except DocumentError as exc:
        response = {"error": exc.category}
    except FileNotFoundError:
        response = {"error": "staged_file_missing"}
    except (MemoryError, RecursionError):
        response = {"error": "extraction_resource_limit"}
    except OSError:
        response = {"error": "invalid_staged_file"}
    except Exception:
        response = {"error": "extraction_failed"}
    sys.stdout.write(json.dumps(response, ensure_ascii=True))


if __name__ == "__main__":
    main()
