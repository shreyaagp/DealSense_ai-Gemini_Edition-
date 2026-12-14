"""Real Gemini calls. Run: RUN_GEMINI_INTEGRATION=1 pytest tests/test_integration.py"""
import os

import pytest
from dotenv import load_dotenv

load_dotenv()

pytestmark = pytest.mark.skipif(
    not (os.getenv("RUN_GEMINI_INTEGRATION") and os.getenv("GEMINI_API_KEY")),
    reason="set RUN_GEMINI_INTEGRATION=1 and GEMINI_API_KEY",
)


def test_live_simulation_and_evaluation():
    from rag.pipeline import HybridRetriever, build_vector_stores
    from tools.tools import initialize_tools
    from utils.evaluation_engine import EvaluationEngine
    from utils.session import init_session_state
    from utils.simulation_engine import SimulationEngine

    sim_store, eval_store = build_vector_stores()
    sim, ev = HybridRetriever(sim_store, 5), HybridRetriever(eval_store, 4)
    t = initialize_tools(sim, ev)
    engine = SimulationEngine(sim, t["simulation_retrieval"], t["stage_manager"], t["sentiment_tracker"])
    state = init_session_state("CFO", "technology", "enterprise", False, 3)
    state.add_message("assistant", engine.generate_opener(state))
    answer = "Our customers see payback within 18 months, and we can phase the rollout to fit budget."
    reply, _ = engine.generate_buyer_response(state, answer)
    state.add_message("user", answer)
    state.add_message("assistant", reply)
    state.transition_to_evaluation()
    card = EvaluationEngine(ev, t["evaluation_retrieval"], t["scoring_engine"]).run_evaluation(state)
    assert card, state.evaluation_error
