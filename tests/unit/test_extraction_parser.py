"""Real parser and resource-limited subprocess tests; no model or external calls."""

import asyncio
import hashlib
import io

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from decisionflow.config import Settings
from decisionflow.knowledge.errors import DocumentError
from decisionflow.knowledge.extraction import extract
from decisionflow.knowledge.extraction_contracts import ExtractedText
from decisionflow.knowledge.extractor import extract_bytes


def pdf_bytes(texts=("First page", "Second page"), *, encrypted=False):
    writer = PdfWriter()
    for text in texts:
        page = writer.add_blank_page(width=300, height=300)
        if text:
            font = DictionaryObject(
                {
                    NameObject("/Type"): NameObject("/Font"),
                    NameObject("/Subtype"): NameObject("/Type1"),
                    NameObject("/BaseFont"): NameObject("/Helvetica"),
                }
            )
            page[NameObject("/Resources")] = DictionaryObject(
                {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
            )
            stream = DecodedStreamObject()
            stream.set_data(f"BT /F1 12 Tf 20 200 Td ({text}) Tj ET".encode())
            page.replace_contents(stream)
    if encrypted:
        writer.encrypt("synthetic-password")
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def test_markdown_normalization_headings_and_fenced_code():
    result = extract_bytes(
        b"# Heading\r\nHello  \r\n\r\n```python\n# Not a heading\n```\n## Next\nWorld",
        "text/markdown",
        200,
        1000,
    )
    assert [s.heading for s in result.segments] == ["Heading", "Next"]
    assert "\r" not in result.text and "# Not a heading" in result.text
    assert result.text[result.segments[1].start : result.segments[1].end] == "## Next\nWorld"
    assert result.text_hash == hashlib.sha256(result.text.encode()).hexdigest()


def test_pdf_pages_have_exact_normalized_locators():
    result = extract_bytes(pdf_bytes(), "application/pdf", 200, 1000)
    assert result.text == "First page\n\nSecond page"
    assert result.page_count == 2
    assert [(s.page, result.text[s.start : s.end]) for s in result.segments] == [
        (1, "First page"),
        (2, "Second page"),
    ]


@pytest.mark.parametrize(
    "data,media,pages,chars,error",
    [
        (b"  \n ", "text/plain", 200, 1000, "empty_extracted_text"),
        (b"\xff", "text/plain", 200, 1000, "invalid_utf8"),
        (b"x" * 101, "text/plain", 200, 100, "extracted_text_too_large"),
        (b"%PDF-invalid", "application/pdf", 200, 1000, "invalid_pdf"),
        (pdf_bytes(encrypted=True), "application/pdf", 200, 1000, "encrypted_pdf"),
        (pdf_bytes(texts=("",)), "application/pdf", 200, 1000, "pdf_page_without_text"),
        (pdf_bytes(texts=("Text", "")), "application/pdf", 200, 1000, "pdf_page_without_text"),
        (pdf_bytes(texts=()), "application/pdf", 200, 1000, "empty_pdf"),
        (pdf_bytes(), "application/pdf", 1, 1000, "pdf_page_limit"),
    ],
)
def test_known_extraction_failures(data, media, pages, chars, error):
    with pytest.raises(DocumentError, match=error):
        extract_bytes(data, media, pages, chars)


def test_locator_contract_rejects_wrong_hash_or_uncovered_text():
    result = extract_bytes(b"Hello", "text/plain", 200, 1000).model_dump()
    with pytest.raises(ValueError):
        ExtractedText.model_validate({**result, "text_hash": "0" * 64})
    result["segments"][0]["start"] = 1
    with pytest.raises(ValueError):
        ExtractedText.model_validate(result)


@pytest.mark.parametrize(
    "media,data",
    [
        ("text/plain", b"Hello"),
        ("text/markdown", b"# Heading\nText"),
        ("application/pdf", pdf_bytes()),
    ],
)
async def test_real_limited_child_extracts_each_format(tmp_path, media, data):
    path = tmp_path / "input"
    path.write_bytes(data)
    result = await extract(Settings(), path, media, len(data), hashlib.sha256(data).hexdigest())
    assert result.text and result.segments


async def test_child_checks_hash_of_the_bytes_it_parses(tmp_path):
    path = tmp_path / "input"
    path.write_bytes(b"Changed")
    with pytest.raises(DocumentError, match="staged_content_changed"):
        await extract(Settings(), path, "text/plain", 7, "0" * 64)


@pytest.mark.parametrize("cancel", [False, True])
async def test_timeout_or_cancellation_kills_and_reaps_child(tmp_path, monkeypatch, cancel):
    original = asyncio.create_subprocess_exec
    children = []

    async def sleeping(*args, **kwargs):
        import sys

        process = await original(sys.executable, "-c", "import time; time.sleep(60)", **kwargs)
        children.append(process)
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", sleeping)
    settings = Settings(document_extraction_timeout_seconds=5 if cancel else 0.1)
    task = asyncio.create_task(extract(settings, tmp_path / "unused", "text/plain", 1, "0" * 64))
    if cancel:
        while not children:
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        with pytest.raises(DocumentError, match="extraction_timeout"):
            await task
    assert len(children) == 1 and children[0].returncode is not None


async def test_subprocess_receives_no_ambient_credentials(tmp_path, monkeypatch):
    original = asyncio.create_subprocess_exec
    monkeypatch.setenv("GEMINI_API_KEY", "synthetic-do-not-forward")

    async def checked(*args, **kwargs):
        assert "GEMINI_API_KEY" not in kwargs["env"]
        assert kwargs["cwd"] == "/"
        return await original(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", checked)
    path = tmp_path / "input"
    path.write_bytes(b"Hello")
    await extract(Settings(), path, "text/plain", 5, hashlib.sha256(b"Hello").hexdigest())


@pytest.mark.parametrize("kind", ["oversized_output", "resource_exit"])
async def test_parser_output_and_abnormal_exit_are_bounded(tmp_path, monkeypatch, kind):
    import sys

    import decisionflow.knowledge.extraction as module

    original = asyncio.create_subprocess_exec
    children = []

    async def controlled(*args, **kwargs):
        code = (
            "import sys; sys.stdout.write('x'*1000); sys.stdout.flush()"
            if kind == "oversized_output"
            else "import os; os._exit(9)"
        )
        process = await original(sys.executable, "-c", code, **kwargs)
        children.append(process)
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", controlled)
    monkeypatch.setattr(module, "MAX_OUTPUT_BYTES", 50)
    with pytest.raises(
        DocumentError,
        match="extraction_output_limit"
        if kind == "oversized_output"
        else "extraction_resource_limit",
    ):
        await extract(Settings(), tmp_path / "unused", "text/plain", 1, "0" * 64)
    assert children[0].returncode is not None


def test_markdown_section_limit():
    with pytest.raises(DocumentError, match="too_many_sections"):
        extract_bytes(("# Heading\nText\n" * 1001).encode(), "text/markdown", 200, 1000000)


async def test_cancellation_while_spawn_returns_still_reaps_child(tmp_path, monkeypatch):
    import sys

    original = asyncio.create_subprocess_exec
    launched, release = asyncio.Event(), asyncio.Event()
    children = []

    async def delayed_handle(*args, **kwargs):
        process = await original(sys.executable, "-c", "import time; time.sleep(60)", **kwargs)
        children.append(process)
        launched.set()
        await release.wait()
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", delayed_handle)
    task = asyncio.create_task(extract(Settings(), tmp_path / "unused", "text/plain", 1, "0" * 64))
    await asyncio.wait_for(launched.wait(), 5)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert children[0].returncode is not None
