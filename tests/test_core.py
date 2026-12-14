import httpx
import pytest
from google.genai import errors

from conftest import FakeClient, scorecard_json
from rag.pipeline import HybridRetriever, build_vector_stores, format_retrieved_docs
from tools.scorecard_schema import parse_scorecard
from tools.tools import initialize_tools
from utils.evaluation_engine import EvaluationEngine
from utils.gemini_client import GeminiError, GeminiService
from utils.session import SimulationPhase, init_session_state
from utils.simulation_engine import SimulationEngine

REP = "We guarantee payback in 18 months with a phased rollout."


def api_error(code):
    return errors.APIError(code, {"error": {"message": "secret-key-123", "status": "X"}})


def service(*items, **kw):
    client = FakeClient(*items)
    return GeminiService(api_key="secret-key-123", client=client, sleep=lambda s: None, **kw), client


@pytest.fixture
def system(fake_rag):
    sim_store, eval_store = build_vector_stores()
    sim, ev = HybridRetriever(sim_store, 5), HybridRetriever(eval_store, 4)
    return sim, ev, initialize_tools(sim, ev)


def engines(system, llm):
    sim, ev, t = system
    return (
        SimulationEngine(sim, t["simulation_retrieval"], t["stage_manager"], t["sentiment_tracker"], llm),
        EvaluationEngine(ev, t["evaluation_retrieval"], t["scoring_engine"], llm),
    )


def new_state(persona="CFO", max_objections=3):
    return init_session_state(persona, "technology", "enterprise", False, max_objections)


@pytest.mark.parametrize("error", [api_error(429), api_error(503), httpx.ReadTimeout("t")])
def test_transient_errors_retry(error):
    llm, client = service(error, "ok")
    assert llm.generate("s", [("user", "hi")]) == "ok"
    assert len(client.calls) == 2


@pytest.mark.parametrize("code", [400, 401, 403, 404])
def test_permanent_errors_do_not_retry_or_leak(code):
    llm, client = service(api_error(code), "ok")
    with pytest.raises(GeminiError) as info:
        llm.generate("s", [("user", "hi")])
    assert len(client.calls) == 1 and "secret" not in str(info.value)


def test_retries_are_bounded_and_empty_is_error():
    llm, client = service(*[api_error(429)] * 4)
    with pytest.raises(GeminiError):
        llm.generate("s", [("user", "hi")])
    assert len(client.calls) == 4
    with pytest.raises(GeminiError):
        service("")[0].generate("s", [("user", "hi")])


def test_missing_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(GeminiError, match="GEMINI_API_KEY"):
        GeminiService().generate("s", [("user", "hi")])


def test_client_initialises():
    assert GeminiService(api_key="dummy").client is not None


@pytest.mark.parametrize("persona,label", [
    ("CFO", "Chief Financial"), ("CTO", "Chief Technology"), ("procurement", "VP of Procurement")])
def test_persona_history_and_limit(system, persona, label):
    llm, client = service("Price is too high.", "Security worries me.", "Contract terms?", "We will think.")
    sim, _ = engines(system, llm)
    state = new_state(persona)
    state.add_message("assistant", sim.generate_opener(state))
    assert label in client.calls[0]["config"].system_instruction

    for i in range(3):
        reply, end = sim.generate_buyer_response(state, f"answer {i}")
        texts = [c.parts[0].text for c in client.calls[-1]["contents"]]
        assert texts.count(f"answer {i}") == 1
        assert [c.role for c in client.calls[-1]["contents"]][:2] == ["user", "model"]
        state.add_message("user", f"answer {i}")
        state.add_message("assistant", reply)
        assert end == (i == 2)
    assert state.objection_count == 3


def test_failed_reply_leaves_state_untouched(system):
    llm, _ = service(api_error(401))
    sim, _ev = engines(system, llm)
    state = new_state()
    with pytest.raises(GeminiError):
        sim.generate_buyer_response(state, "hello")
    assert state.messages == [] and state.objection_count == 0


def test_stage_progression_reaches_closing(system):
    tool = system[2]["stage_manager"]
    stage = "discovery"
    for text in ["security architecture", "price and budget", "legal terms", "ready to sign"]:
        stage = tool.run(stage, [{"content": text}], ["a"], 0.2, objections_in_stage=2).data["current_stage"]
    assert stage == "closing"
    assert not tool.run("discovery", [{"content": "capital"}], ["a"], 0.9).data["advanced"]
    assert not tool.run("bogus", [], [], 0.1).success


def test_sentiment(system):
    tool = system[2]["sentiment_tracker"]
    assert tool.run(["Fair point, that makes sense."], 0.2).data["sentiment_score"] > 0.2
    assert tool.run(["Not convinced."], 0.2).data["sentiment_score"] < 0.2


def test_indexes_are_separate_and_filters_hold(system):
    sim, ev, tools = system
    sim_types = {d.metadata["document_type"] for d in sim.vector_store.docstore._dict.values()}
    eval_types = {d.metadata["document_type"] for d in ev.vector_store.docstore._dict.values()}
    assert "playbook" not in sim_types and eval_types == {"transcript", "playbook"}
    for objection in ["budget", "security", "general"]:
        found = ev.retrieve_eval_context("x", objection, "CFO")
        assert all(d.metadata["outcome"] == "won" for d in found["winning_patterns"])
        assert all(d.metadata["outcome"] == "lost" for d in found["losing_patterns"])
    bench = tools["evaluation_retrieval"].run("t", ["budget"], "CFO").data["benchmarks"]["budget"]
    assert all(bench.values())  # losing patterns and playbook used to be empty
    docs = sim.retrieve_sim_context("procurement", "retail", "enterprise", "negotiation", "discount")
    assert docs and {d.metadata["persona"] for d in docs} <= {"procurement", "all"}
    assert format_retrieved_docs([]) == "No relevant context found."
    assert build_vector_stores() and build_vector_stores(force_rebuild=True)  # load + rebuild


def test_scorecard_parsing():
    messages = [REP]
    assert parse_scorecard(f"```json\n{scorecard_json()}\n```", messages)
    assert parse_scorecard(f"Here: {scorecard_json()} done", messages)
    for bad in ["", "not json", "{}", scorecard_json(score=11), scorecard_json(quote="invented words"),
                scorecard_json().replace('"uncertain"', '"maybe"')]:
        with pytest.raises(ValueError):
            parse_scorecard(bad, messages)


def evaluated(system, *items):
    llm, client = service(*items)
    _, evaluation = engines(system, llm)
    state = new_state()
    state.add_message("assistant", "Why so expensive?")
    state.add_message("user", REP)
    state.transition_to_evaluation()
    return evaluation.run_evaluation(state), state, client


def test_evaluation_retries_bad_output_once(system):
    card, state, client = evaluated(system, "garbage", scorecard_json())
    assert card and state.phase == SimulationPhase.COMPLETE and len(client.calls) == 2


@pytest.mark.parametrize("items", [("garbage", "garbage"), (api_error(401),)])
def test_evaluation_failure_is_not_faked(system, items):
    card, state, _ = evaluated(system, *items)
    assert card is None and state.scorecard is None and state.evaluation_error
    assert state.phase == SimulationPhase.EVALUATION


def test_new_sessions_are_clean():
    a, b = new_state(), new_state()
    a.record_objection("x", "budget")
    assert a.session_id != b.session_id and b.objection_count == 0 and b.objection_keys == set()
