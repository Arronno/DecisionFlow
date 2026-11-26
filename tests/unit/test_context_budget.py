"""Whole-turn selection and fail-closed mandatory prompt budgets."""

import pytest

from decisionflow.services.context import ContextOverflow, assemble, estimated_tokens


def test_whole_turns_and_preferences_fit_without_slicing():
    required = {"question": "current request", "evidence": "exact quotation"}
    recent = [
        {"user": "old " * 300, "assistant": "reply " * 300},
        {"user": "recent question", "assistant": "complete response"},
    ]
    result, estimate = assemble(
        required,
        {"memories": [{"content": "prefer local"}], "recent_turns": recent},
        overhead=50,
        target=350,
    )
    assert result["evidence"] == required["evidence"]
    assert result["continuity"]["recent_turns"] == recent[1:]
    assert result["continuity"]["memories"] == [{"content": "prefer local"}]
    assert estimate <= 350
    assert recent[0]["user"].startswith("old ")


def test_mandatory_context_overflow_and_output_thinking_reserve():
    with pytest.raises(ContextOverflow):
        assemble(
            {"question": "x" * 300},
            {},
            overhead=20,
            target=1000,
            window=500,
            output=300,
            thinking=100,
        )
    with pytest.raises(ContextOverflow):
        assemble({"evidence": "x" * 300}, {}, overhead=20, target=100)


def test_unicode_estimates_and_no_optional_mutation():
    assert estimated_tokens("你好") > len("你好".encode())
    original = {"question": "current"}
    output, _ = assemble(original, {}, overhead=0)
    assert output == original
    assert output is not original
