"""Browser flows use authenticated API calls and explicit review/live consent."""

import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "src/decisionflow/ui/app.py"


def widget(items, label):
    return next(item for item in items if item.label == label)


@pytest.fixture
def ui(monkeypatch):
    project = str(uuid4())
    run = str(uuid4())
    report = json.loads((ROOT / "docs/examples/reports/complete.json").read_text())
    state = {"runs": [], "status": "awaiting_review", "calls": [], "tickets": []}

    def request(method, url, **kwargs):
        path = httpx.URL(url).path
        assert kwargs["headers"]["Authorization"] == "Bearer operator-test"
        state["calls"].append((method, path, kwargs))
        value = {}
        headers = {}
        if path == "/api/v1/projects":
            value = [{"id": project, "name": "Local project"}]
        elif path == "/api/v1/research/runs":
            if method == "POST":
                assert kwargs["headers"]["Idempotency-Key"]
                state["runs"] = [
                    {
                        "id": run,
                        "question": kwargs["json"]["question"],
                        "status": state["status"],
                        "thread_id": str(uuid4()),
                    }
                ]
                value = state["runs"][0]
            else:
                value = state["runs"]
        elif path.endswith("/report"):
            value = report
            headers = {"Report-Revision": "1"}
        elif path.endswith("/reviews"):
            value = []
        elif path.endswith("/review"):
            state["status"] = "approved"
        elif path.endswith("/tickets"):
            state["tickets"].append(kwargs["json"])
            value = {"id": str(uuid4())}
        else:
            value = {"status": state["status"], "report_revision": 1, "usage": []}
        return httpx.Response(200, json=value, headers=headers, request=httpx.Request(method, url))

    monkeypatch.setattr(httpx, "request", request)
    return AppTest.from_file(str(APP), default_timeout=15), state


def test_token_gate_and_submit_review_ticket_flow(ui):
    app, state = ui
    app.run()
    assert not app.exception and state["calls"] == []
    widget(app.text_input, "Operator token").input("operator-test").run()
    widget(app.text_area, "Research question").input("Which option should I choose?")
    widget(app.button, "Start research").click().run()
    assert not app.exception
    assert len(state["runs"]) == 1
    assert any("Report" in item.value for item in app.subheader)
    widget(app.button, "Submit review").click().run()
    assert not app.exception and state["status"] == "approved"
    widget(app.button, "Save local draft").click().run()
    assert not app.exception and state["tickets"][0]["revision"] == 1


def test_live_mode_requires_explicit_consent(ui, monkeypatch):
    app, state = ui
    monkeypatch.setenv("LLM_MODE", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "synthetic-not-a-real-key")
    app.run()
    widget(app.text_input, "Operator token").input("operator-test").run()
    widget(app.text_area, "Research question").input("A live question")
    widget(app.button, "Start research").click().run()
    assert state["runs"] == []
    assert any("Confirm Gemini" in item.value for item in app.error)
    widget(app.checkbox, "Allow Gemini calls for this research (uses API quota)").check()
    widget(app.button, "Start research").click().run()
    assert not app.exception
    submissions = [c for c in state["calls"] if c[0] == "POST"]
    assert submissions[0][2]["json"]["allow_live"] is True
    assert (
        widget(app.checkbox, "Allow Gemini calls for this research (uses API quota)").value is False
    )
