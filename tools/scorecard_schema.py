"""
Validation of the evaluation scorecard returned by the LLM.
"""

import json
import re
from typing import List, Literal

from pydantic import BaseModel, ConfigDict, Field


class _Strict(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)


class Dimension(_Strict):
    score: int = Field(ge=1, le=10)
    evidence_quote: str = Field(min_length=1)
    benchmark_comparison: str = Field(min_length=1)
    reasoning: str = Field(min_length=1)
    improvement: str = Field(min_length=1)


class Scores(_Strict):
    communication_clarity: Dimension
    objection_handling: Dimension
    competitive_positioning: Dimension
    pricing_defense: Dimension
    deal_outcome_probability: Dimension


class TurningPoint(_Strict):
    moment: str
    rep_response: str
    impact: Literal["positive", "negative"]
    explanation: str


class Scorecard(_Strict):
    overall_assessment: str = Field(min_length=1)
    deal_outcome_prediction: Literal["won", "lost", "uncertain"]
    outcome_confidence: float = Field(ge=0, le=1)
    scores: Scores
    key_turning_points: List[TurningPoint]
    critical_failures: List[str]
    standout_strengths: List[str]
    priority_coaching_actions: List[str] = Field(min_length=1)


def extract_json(raw: str) -> dict:
    """Parse the first JSON object in the text, ignoring code fences or preamble."""
    start = raw.find("{")
    if start == -1:
        raise ValueError("No JSON object found in the response.")
    obj, _ = json.JSONDecoder().raw_decode(raw[start:])
    return obj


def _normalise(text: str) -> str:
    text = text.translate(str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"'}))
    text = re.sub(r"[*_`\"]", "", text)
    return " ".join(text.lower().split())


def quote_in_messages(quote: str, messages: List[str]) -> bool:
    """True if every fragment of the quote (split on ellipses) appears in one message."""
    quote = re.sub(r"^\s*\[[^\]]+\]:\s*", "", quote)
    fragments = [_normalise(f).strip(" .") for f in re.split(r"\.\.\.|…", quote)]
    fragments = [f for f in fragments if f]
    if not fragments:
        return False
    for message in map(_normalise, messages):
        if all(f in message for f in fragments):
            return len(" ".join(fragments)) >= min(8, len(message.strip(" .")))
    return False


def parse_scorecard(raw: str, messages: List[str]) -> dict:
    """Return a validated scorecard dict or raise ValueError describing the problem."""
    scorecard = Scorecard.model_validate(extract_json(raw)).model_dump()
    for name, dimension in scorecard["scores"].items():
        if not quote_in_messages(dimension["evidence_quote"], messages):
            raise ValueError(f"scores.{name}.evidence_quote is not an exact quote from the transcript.")
    return scorecard
