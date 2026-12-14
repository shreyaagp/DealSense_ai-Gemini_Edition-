import hashlib
import json
from types import SimpleNamespace

import pytest
from langchain_core.embeddings import Embeddings

import rag.pipeline as pipeline


class FakeEmbeddings(Embeddings):
    """Deterministic bag-of-words vectors: no model download needed."""

    def _vec(self, text):
        v = [0.0] * 64
        for word in text.lower().split():
            v[int(hashlib.md5(word.encode()).hexdigest(), 16) % 64] += 1.0
        norm = sum(x * x for x in v) ** 0.5 or 1.0
        return [x / norm for x in v]

    def embed_documents(self, texts):
        return [self._vec(t) for t in texts]

    def embed_query(self, text):
        return self._vec(text)


@pytest.fixture
def fake_rag(monkeypatch, tmp_path):
    monkeypatch.setattr(pipeline, "get_embeddings", FakeEmbeddings)
    monkeypatch.setattr(pipeline, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(pipeline, "SIM_INDEX_PATH", tmp_path / "sim")
    monkeypatch.setattr(pipeline, "EVAL_INDEX_PATH", tmp_path / "eval")


def scorecard_json(quote="We guarantee payback in 18 months", score=7):
    dim = {"score": score, "evidence_quote": quote, "benchmark_comparison": "b",
           "reasoning": "r", "improvement": "i"}
    return json.dumps({
        "overall_assessment": "Solid.", "deal_outcome_prediction": "uncertain",
        "outcome_confidence": 0.6,
        "scores": {k: dim for k in [
            "communication_clarity", "objection_handling", "competitive_positioning",
            "pricing_defense", "deal_outcome_probability"]},
        "key_turning_points": [], "critical_failures": [], "standout_strengths": ["ROI"],
        "priority_coaching_actions": ["Quantify TCO"],
    })


class FakeClient:
    """Stands in for genai.Client. Items are reply strings or exceptions."""

    def __init__(self, *items):
        self.items, self.calls = list(items), []
        self.models = self

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        return SimpleNamespace(text=item)
