"""Model-token windows with exact normalized-snapshot offsets and page/section boundaries."""

from dataclasses import dataclass

from tokenizers import Tokenizer

from decisionflow.knowledge.errors import DocumentError
from decisionflow.knowledge.extraction_contracts import ExtractedText


@dataclass(frozen=True)
class Chunk:
    start: int
    end: int
    text: str
    tokens: int
    page: int | None
    heading: str | None


def chunks(
    snapshot: ExtractedText,
    tokenizer: Tokenizer,
    target: int = 200,
    overlap: int = 30,
    maximum: int = 2000,
) -> list[Chunk]:
    if not 180 <= target <= 220 or not 0 <= overlap < target or not 1 <= maximum <= 5000:
        raise ValueError("Invalid chunk limits")
    result: list[Chunk] = []
    for segment in snapshot.segments:
        text = snapshot.text[segment.start : segment.end]
        encoding = tokenizer.encode(text, add_special_tokens=False)
        offsets = encoding.offsets
        first = 0
        while first < len(offsets):
            stop = min(first + target, len(offsets))
            start = offsets[first][0]
            while True:
                end = offsets[stop - 1][1]
                fragment = text[start:end]
                count = len(tokenizer.encode(fragment, add_special_tokens=False).ids)
                if count <= target:
                    break
                stop -= 1
                if stop <= first:
                    raise DocumentError("chunk_tokenization_failed")
            if not fragment.strip() or len(fragment) > 12000:
                raise DocumentError("chunk_text_too_large")
            result.append(
                Chunk(
                    segment.start + start,
                    segment.start + end,
                    fragment,
                    count,
                    segment.page,
                    segment.heading,
                )
            )
            if len(result) > maximum:
                raise DocumentError("index_chunk_limit")
            if stop == len(offsets):
                break
            first = max(first + 1, stop - overlap)
    if not result:
        raise DocumentError("no_indexable_tokens")
    return result
