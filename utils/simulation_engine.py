"""
Simulation engine: orchestrates buyer persona responses using Google Gemini.
"""

import re
from typing import Tuple

from prompts.system_prompts import build_simulation_prompt
from utils.gemini_client import GeminiService
from utils.session import SessionState

OBJECTION_KEYWORDS = {
    "budget": ["price", "cost", "expensive", "budget", "cheaper", "afford", "discount", "roi"],
    "security": ["security", "compliance", "hipaa", "fedramp", "gdpr", "privacy", "breach", "encryption"],
    "technical_architecture": ["architecture", "scalability", "api", "latency", "performance", "infrastructure"],
    "vendor_lock_in": ["lock-in", "proprietary", "switch", "migrate", "portability", "exit", "format"],
    "implementation_risk": ["implementation", "timeline", "delay", "risk", "late", "on-time", "rollout"],
    "competitive": ["competitor", "alternative", "techforce", "nexus", "other vendor", "compared to"],
    "price_discount": ["discount", "10%", "15%", "20%", "lower", "match", "beat"],
}

# The Gemini conversation must open with a user turn; this one precedes the buyer's opener.
KICKOFF = (
    "Start the negotiation. Introduce yourself briefly (role only), then open with "
    "your first skeptical challenge. Be direct and professional."
)


def infer_objection_type(text: str) -> str:
    text_lower = text.lower()
    scores = {
        k: sum(1 for kw in v if re.search(rf"(?<!\w){re.escape(kw)}(?:s|es)?(?!\w)", text_lower))
        for k, v in OBJECTION_KEYWORDS.items()
    }
    return max(scores, key=scores.get) if max(scores.values()) > 0 else "general"


class SimulationEngine:
    def __init__(self, sim_retriever, sim_retrieval_tool, stage_manager, sentiment_tracker, llm=None):
        self.sim_retriever = sim_retriever
        self.sim_retrieval_tool = sim_retrieval_tool
        self.stage_manager = stage_manager
        self.sentiment_tracker = sentiment_tracker
        self.llm = llm or GeminiService()

    def generate_opener(self, state: SessionState) -> str:
        system_prompt = self._system_prompt(state, "opening introduction skepticism")
        opener = self.llm.generate(system_prompt, [("user", KICKOFF)])
        state.record_objection(opener, infer_objection_type(opener))
        return opener

    def generate_buyer_response(self, state: SessionState, user_message: str) -> Tuple[str, bool]:
        """
        Does not add messages to state: the caller records both turns after success,
        so a failed API call leaves the conversation untouched.
        """
        # The rep is answering the last allowed objection.
        final_turn = state.objection_count >= state.max_objections
        system_prompt = self._system_prompt(state, self._objection_focus(state), final_turn)
        turns = [("user", KICKOFF)]
        turns += [(m["role"], m["content"]) for m in state.get_conversation_history()]
        turns.append(("user", user_message))
        buyer_response = self.llm.generate(system_prompt, turns)

        self._update_state(state, user_message, buyer_response, final_turn)
        should_end, _ = state.should_end_simulation(final_turn=final_turn)
        return buyer_response, should_end

    def _system_prompt(self, state: SessionState, objection_focus: str, final_turn: bool = False) -> str:
        result = self.sim_retrieval_tool.run(
            persona=state.persona, industry=state.industry, deal_size=state.deal_size,
            stage=state.current_stage, objection_focus=objection_focus,
            session_id=state.session_id,
        )
        return build_simulation_prompt(
            persona=state.persona, industry=state.industry, deal_size=state.deal_size,
            current_stage=state.current_stage, objections_raised=state.objections_raised,
            retrieved_context=result.data.get("context", ""),
            competitor_mode=state.competitor_mode, final_turn=final_turn,
        )

    def _objection_focus(self, state: SessionState) -> str:
        stage_map = {
            "discovery": "roi budget financial justification",
            "technical_review": "security architecture scalability compliance",
            "negotiation": "price discount competitive alternatives",
            "legal_review": "vendor lock-in implementation risk contract terms",
            "closing": "final conditions approval process",
        }
        base = stage_map.get(state.current_stage, "general concerns")
        return base + " competitor comparison" if state.competitor_mode else base

    def _update_state(self, state: SessionState, user_msg: str, buyer_response: str, final_turn: bool) -> None:
        if not final_turn:
            state.record_objection(buyer_response, infer_objection_type(buyer_response))
        sentiment = self.sentiment_tracker.run(
            buyer_messages=[buyer_response],  # only the new reply, so signals count once
            current_sentiment_score=state.sentiment_score,
        )
        if sentiment.success:
            state.update_sentiment(sentiment.data["sentiment_score"])
        all_msgs = state.get_conversation_history() + [
            {"role": "user", "content": user_msg},
            {"role": "assistant", "content": buyer_response},
        ]
        stage = self.stage_manager.run(
            current_stage=state.current_stage, conversation_history=all_msgs,
            objections_raised=state.objections_raised, sentiment_score=state.sentiment_score,
            objections_in_stage=state.stage_objection_count,
        )
        if stage.success and stage.data.get("advanced"):
            state.update_stage(stage.data["current_stage"])
