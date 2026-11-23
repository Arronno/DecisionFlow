"""Bounded parser subprocess lifecycle; cancellation kills and reaps the child."""

import asyncio
import json
import sys
from contextlib import suppress
from pathlib import Path

from pydantic import ValidationError

from decisionflow.config import Settings
from decisionflow.knowledge.errors import DocumentError
from decisionflow.knowledge.extraction_contracts import EXTRACTOR_VERSION, ExtractedText

MAX_OUTPUT_BYTES = 8_000_000
ERRORS = frozenset(
    {
        "staged_file_missing",
        "staged_content_changed",
        "invalid_staged_file",
        "document_too_large",
        "encrypted_pdf",
        "empty_pdf",
        "pdf_page_limit",
        "pdf_page_without_text",
        "invalid_pdf",
        "empty_extracted_text",
        "extracted_text_too_large",
        "too_many_sections",
        "invalid_utf8",
        "binary_text_document",
        "extraction_resource_limit",
        "extraction_failed",
    }
)


async def extract(
    settings: Settings,
    path: Path,
    media_type: str,
    size_bytes: int,
    content_hash: str,
) -> ExtractedText:
    payload = json.dumps(
        {
            "path": str(path),
            "media_type": media_type,
            "size_bytes": size_bytes,
            "content_hash": content_hash,
            "max_bytes": settings.document_max_bytes,
            "max_pages": settings.document_max_pages,
            "max_characters": settings.document_max_text_characters,
            "cpu_seconds": settings.document_extraction_cpu_seconds,
            "memory_mb": settings.document_extraction_memory_mb,
        }
    ).encode()
    if len(payload) >= 8192:
        raise DocumentError("extraction_configuration_error")
    process = None
    spawning = None
    try:
        async with asyncio.timeout(settings.document_extraction_timeout_seconds):
            spawning = asyncio.create_task(
                asyncio.create_subprocess_exec(
                    sys.executable,
                    "-m",
                    "decisionflow.knowledge.extractor",
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                    cwd="/",
                    env={"PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"},
                )
            )
            process = await asyncio.shield(spawning)
            assert process.stdin is not None and process.stdout is not None
            process.stdin.write(payload)
            await process.stdin.drain()
            process.stdin.close()
            output = bytearray()
            while block := await process.stdout.read(65536):
                if len(output) + len(block) > MAX_OUTPUT_BYTES:
                    raise DocumentError("extraction_output_limit")
                output.extend(block)
            await process.wait()
            if process.returncode != 0:
                raise DocumentError("extraction_resource_limit")
            try:
                response = json.loads(output)
                if not isinstance(response, dict):
                    raise ValueError
                if "error" in response:
                    raise DocumentError(
                        response["error"] if response["error"] in ERRORS else "extraction_failed"
                    )
                result = ExtractedText.model_validate(response["result"])
                if (
                    result.extractor_version != EXTRACTOR_VERSION
                    or len(result.text) > settings.document_max_text_characters
                ):
                    raise ValueError
                if (
                    result.page_count is not None
                    and result.page_count > settings.document_max_pages
                ):
                    raise ValueError
                return result
            except (ValueError, KeyError, TypeError, ValidationError) as exc:
                if isinstance(exc, DocumentError):
                    raise
                raise DocumentError("extraction_protocol_error") from None
    except TimeoutError:
        raise DocumentError("extraction_timeout") from None
    finally:
        # Cancellation can arrive after the OS spawn but before its handle is returned.
        if process is None and spawning is not None:
            with suppress(Exception):
                process = await spawning
        if process is not None and process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()
