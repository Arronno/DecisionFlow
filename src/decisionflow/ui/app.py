"""Minimal Streamlit operator workspace. Run through start.sh or streamlit run."""

import json
import os
from typing import Any
from uuid import uuid4

import httpx
import streamlit as st

from decisionflow.config import Settings


class UIError(Exception):
    pass


def api(method: str, path: str, *, operation: str | None = None, **kwargs: Any) -> httpx.Response:
    headers = {"Authorization": f"Bearer {st.session_state.get('operator_token', '')}"}
    if operation:
        # Retain keys through transport failures; clear only after a confirmed response.
        keys = st.session_state.setdefault("operation_keys", {})
        headers["Idempotency-Key"] = keys.setdefault(operation, uuid4().hex)
    try:
        response = httpx.request(
            method,
            os.environ.get("DECISIONFLOW_API_URL", "http://127.0.0.1:8000") + path,
            headers=headers,
            timeout=30,
            **kwargs,
        )
    except httpx.HTTPError:
        raise UIError("Cannot reach the API. Check that start.sh is running, then retry.") from None
    if response.status_code >= 400:
        messages = {
            401: "Invalid operator token. Check .env.",
            404: "Project, run or report not found.",
            409: "This action conflicts with the current revision or run state. Refresh first.",
            422: "Check your input and required feedback.",
            503: "Service unavailable. Retry the same action shortly.",
        }
        raise UIError(messages.get(response.status_code, "The request could not be completed."))
    if operation:
        st.session_state.operation_keys.pop(operation, None)
    return response


def mutation(method: str, path: str, payload: dict[str, Any], **kwargs: Any) -> httpx.Response:
    # The payload is part of the replay identity: edited requests get distinct keys.
    identity = path + json.dumps(payload, sort_keys=True)
    return api(method, path, operation=identity, json=payload, **kwargs)


def report_view(report: dict[str, Any], revision: int) -> None:
    st.subheader(f"Report · revision {revision}")
    st.text(report["executive_summary"])
    st.caption(f"Coverage: {report['coverage']} · As of: {report['as_of']}")
    st.markdown("**Decision**")
    decision = report["decision"]
    choice = next(
        (
            option["name"]
            for option in report["analysis"]["alternatives"]
            if option["id"] == decision.get("alternative_id")
        ),
        None,
    )
    st.text(
        f"Recommended option: {choice}" if decision["kind"] == "recommend" else "Decision: abstain"
    )
    st.text(decision.get("rationale", decision.get("reason", "")))
    for option in report["analysis"]["alternatives"]:
        with st.expander(option["name"]):
            for field in ("pros", "cons", "tradeoffs"):
                st.text(field.capitalize() + ": " + "; ".join(option[field]))
            st.text(option["feasibility"])
    st.markdown("**Findings**")
    for claim in report["analysis"]["claims"]:
        st.text(claim["text"])
    for limitation in report.get("limitations", []):
        st.text("Limitation: " + limitation)
    with st.expander("Evidence and references"):
        sources = {source["id"]: source for source in report["references"]}
        for evidence in report["evidence"]:
            source = sources[evidence["source_id"]]
            st.text(f"{source['title']} · {evidence['locator']}")
            st.code(evidence["excerpt"], language=None)
    st.download_button(
        "Download report JSON",
        json.dumps(report, indent=2),
        file_name=f"decision-brief-r{revision}.json",
        mime="application/json",
    )


def workspace(mode: str) -> None:
    if st.session_state.pop("reset_live_consent", False):
        st.session_state.research_live_consent = False
    projects = api("GET", "/api/v1/projects", params={"limit": 100}).json()
    with st.sidebar:
        with st.form("new_project"):
            name = st.text_input("New project name", max_chars=200)
            if st.form_submit_button("Create project"):
                if not name.strip():
                    st.error("Enter a project name.")
                else:
                    project = mutation("POST", "/api/v1/projects", {"name": name.strip()}).json()
                    st.session_state.project_id = project["id"]
                    st.rerun()
        if not projects:
            st.info("Create your first project.")
            return
        names = {p["id"]: p["name"] for p in projects}
        if st.session_state.get("project_id") not in names:
            st.session_state.project_id = projects[0]["id"]
        project_id = st.selectbox(
            "Project", list(names), format_func=lambda key: names[key], key="project_id"
        )
    params = {"project_id": project_id}
    runs = api("GET", "/api/v1/research/runs", params={**params, "limit": 100}).json()
    run_ids = [run["id"] for run in runs]
    run_map = {run["id"]: run for run in runs}
    pending = st.session_state.pop("pending_run_id", None)
    if pending in run_ids:
        st.session_state.run_id = pending
    if st.session_state.get("run_id") not in run_ids:
        st.session_state.run_id = run_ids[0] if run_ids else None
    selected = None
    if runs:
        selected_id = st.selectbox(
            "Research history",
            run_ids,
            format_func=lambda key: f"{run_map[key]['question'][:80]} · {run_map[key]['status']}",
            key="run_id",
        )
        selected = run_map[selected_id]
    with st.form("research"):
        question = st.text_area(
            "Research question",
            max_chars=4000,
            placeholder="What decision would you like to research?",
        )
        follow = st.checkbox(
            "Continue the selected conversation",
            disabled=not selected
            or selected["status"] not in ("approved", "rejected", "failed", "cancelled"),
        )
        allow_live = (
            st.checkbox(
                "Allow Gemini calls for this research (uses API quota)", key="research_live_consent"
            )
            if mode == "gemini"
            else False
        )
        if st.form_submit_button("Start research", type="primary"):
            if not question.strip():
                st.error("Enter a research question.")
            elif mode == "gemini" and not allow_live:
                st.error("Confirm Gemini usage before starting live research.")
            else:
                payload = {
                    "project_id": project_id,
                    "question": question.strip(),
                    "allow_live": allow_live,
                }
                if (
                    follow
                    and selected
                    and selected["status"] in ("approved", "rejected", "failed", "cancelled")
                ):
                    payload["thread_id"] = selected["thread_id"]
                run = mutation("POST", "/api/v1/research/runs", payload).json()
                st.session_state.pending_run_id = run["id"]
                st.session_state.reset_live_consent = True
                st.rerun()
    if selected:
        run_panel(project_id, selected["id"], mode)


@st.fragment(run_every="3s")
def run_panel(project_id: str, run_id: str, mode: str) -> None:
    try:
        params = {"project_id": project_id}
        path = f"/api/v1/research/runs/{run_id}"
        status = api("GET", path, params=params).json()
        st.info("Status: " + status["status"].replace("_", " "))
        if status.get("stop_reason"):
            st.text("Reason: " + status["stop_reason"])
        if status["status"] == "paused_quota":
            consent = (
                st.checkbox(
                    "Allow more Gemini calls after cooldown", key=f"resume-consent-{run_id}"
                )
                if mode == "gemini"
                else True
            )
            if st.button("Resume research", key=f"resume-{run_id}", disabled=not consent):
                mutation("POST", path + "/resume", {}, params=params)
                st.rerun()
        if "report_revision" not in status:
            st.caption("The worker is processing this request. Status refreshes automatically.")
            return
        response = api("GET", path + "/report", params=params)
        report = response.json()
        revision = int(response.headers["Report-Revision"])
        report_view(report, revision)
        if status["status"] == "awaiting_review":
            with st.form(f"review-{run_id}-{revision}"):
                decision = st.selectbox("Review decision", ["approve", "reject", "revise"])
                feedback = st.text_area("Feedback (required for revisions)", max_chars=1000)
                consent = (
                    st.checkbox("Allow additional Gemini calls if requesting a revision")
                    if mode == "gemini"
                    else True
                )
                if st.form_submit_button("Submit review"):
                    if decision == "revise" and (not feedback.strip() or not consent):
                        st.error("Provide revision feedback and confirm live usage if applicable.")
                    else:
                        mutation(
                            "POST",
                            path + "/review",
                            {"revision": revision, "decision": decision, "feedback": feedback},
                            params=params,
                        )
                        st.rerun()
        if status["status"] == "approved":
            st.subheader("Approved local tickets")
            for ticket in report["proposed_tickets"]:
                st.text(ticket["title"])
                if st.button("Save local draft", key=f"ticket-{run_id}-{revision}-{ticket['id']}"):
                    result = mutation(
                        "POST",
                        path + "/tickets",
                        {"revision": revision, "proposal_id": ticket["id"]},
                        params=params,
                    ).json()
                    st.success("Local draft saved: " + result["id"])
        with st.expander("Usage and review history"):
            st.json(status.get("usage", []))
            st.json(api("GET", path + "/reviews", params=params).json())
    except UIError as exc:
        st.error(str(exc))


def main() -> None:
    st.set_page_config(page_title="DecisionFlow", page_icon="◈", layout="centered")
    st.title("DecisionFlow")
    st.caption("Research a decision, inspect its evidence, and review the result.")
    try:
        mode = Settings().llm_mode
    except ValueError:
        st.error("Invalid application configuration. Check your .env settings.")
        return
    with st.sidebar:
        st.subheader("Operator access")
        st.text_input(
            "Operator token",
            type="password",
            key="operator_token",
            help="Use OPERATOR_API_TOKEN from .env. Sent only to the configured backend.",
        )
        st.caption(
            "Gemini mode · live calls require confirmation"
            if mode == "gemini"
            else "Mock mode · synthetic research, no Gemini calls"
        )
        st.button("Refresh", on_click=lambda: None)
    if not st.session_state.get("operator_token"):
        st.info("Enter your operator token in the sidebar to begin.")
        return
    try:
        workspace(mode)
    except UIError as exc:
        st.error(str(exc))


if __name__ == "__main__":
    main()
