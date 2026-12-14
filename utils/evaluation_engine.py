"""
Evaluation engine: orchestrates post-simulation forensic scoring using Google Gemini.
Separate from simulation — never leaks during active simulation.
"""

from typing import Dict, Optional

from prompts.system_prompts import EVALUATION_SYSTEM_PROMPT
from utils.gemini_client import GeminiError, GeminiService
from utils.session import SessionState

MAX_ATTEMPTS = 2  # one controlled retry for malformed output


class EvaluationEngine:
    def __init__(self, eval_retriever, eval_retrieval_tool, scoring_engine, llm=None):
        self.eval_retriever = eval_retriever
        self.eval_retrieval_tool = eval_retrieval_tool
        self.scoring_engine = scoring_engine
        self.llm = llm or GeminiService()

    def run_evaluation(self, state: SessionState) -> Optional[Dict]:
        """Return a validated scorecard, or None with state.evaluation_error set."""
        state.evaluation_error = None
        if not any(m.role == "user" for m in state.messages):
            return self._fail(state, "There are no sales rep messages to evaluate.")

        retrieval = self.eval_retrieval_tool.run(
            transcript=state.get_transcript(),
            objection_types_encountered=state.objection_types_encountered or ["budget"],
            persona=state.persona,
        )
        if not retrieval.success:
            return self._fail(state, f"Could not retrieve evaluation benchmarks: {retrieval.error}")
        state.evaluation_context = retrieval.data

        feedback = None
        for _ in range(MAX_ATTEMPTS):
            try:
                result = self.scoring_engine.run(
                    transcript=state.get_transcript(),
                    evaluation_context=retrieval.data,
                    persona=state.persona,
                    industry=state.industry,
                    llm_callable=self._call_llm,
                    eval_system_prompt=EVALUATION_SYSTEM_PROMPT,
                    model=self.llm.model,
                    messages=[m.content for m in state.messages],
                    feedback=feedback,
                )
            except GeminiError as e:
                return self._fail(state, str(e))
            if result.success:
                state.set_scorecard(result.data["scorecard"])
                return state.scorecard
            feedback = result.error
        return self._fail(state, f"Gemini did not return a valid scorecard. {feedback}")

    def _call_llm(self, system_prompt: str, user_message: str) -> str:
        return self.llm.generate(
            system_prompt, [("user", user_message)],
            max_output_tokens=16000, temperature=0.2, thinking_level="medium", json_mode=True,
        )

    def _fail(self, state: SessionState, message: str) -> None:
        state.evaluation_error = message
        return None
