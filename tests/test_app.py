"""Drives the real Streamlit UI with Gemini and embeddings mocked."""
from pathlib import Path

import streamlit as st
from streamlit.testing.v1 import AppTest

from conftest import scorecard_json
from utils.gemini_client import GeminiError, GeminiService

APP = str(Path(__file__).resolve().parent.parent / "app.py")
REP = "We guarantee payback in 18 months, saving $2M <b>net</b>."


def click(at, text):
    next(b for b in at.button if text in b.label).click()
    at.run()


def test_full_lifecycle(fake_rag, monkeypatch):
    fail = {"reply": False, "eval": True}

    def generate(self, system, turns, **kw):
        if kw.get("json_mode"):
            if fail["eval"]:
                raise GeminiError("quota")
            return scorecard_json(quote="We guarantee payback in 18 months")
        if fail["reply"]:
            raise GeminiError("boom")
        return f"Objection number {len(turns)}: price of $1M?"

    monkeypatch.setattr(GeminiService, "generate", generate)
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key-xyz")
    st.cache_resource.clear()
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception

    click(at, "Start Simulation")
    state = at.session_state["session"]
    assert len(state.messages) == 1

    click(at, "End & Evaluate")  # nothing to evaluate yet
    assert state.phase.value == "simulation" and at.warning

    fail["reply"] = True
    at.chat_input[0].set_value(REP).run()
    assert len(state.messages) == 1 and at.error

    fail["reply"] = False
    at.chat_input[0].set_value(REP).run()
    assert [m.role for m in state.messages] == ["assistant", "user", "assistant"]
    assert any("&lt;b&gt;net&lt;/b&gt;" in m.value for m in at.markdown)

    click(at, "End & Evaluate")
    assert state.evaluation_error and state.scorecard is None

    fail["eval"] = False
    click(at, "Retry Evaluation")
    assert not at.exception
    assert state.phase.value == "complete" and len(at.metric) >= 7
    assert not any("dummy-key-xyz" in str(e.value) for e in [*at.markdown, *at.success])

    old_id = state.session_id
    click(at, "New Simulation")
    assert at.session_state["session"] is None
    click(at, "Start Simulation")
    assert at.session_state["session"].session_id != old_id
    assert len(at.session_state["session"].messages) == 1
