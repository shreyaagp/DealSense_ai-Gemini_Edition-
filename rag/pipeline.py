"""
RAG Pipeline: Vector store creation and dual retriever implementation.
Handles both simulation retrieval and evaluation retrieval.
"""

import os
import hashlib
import json
from typing import List, Dict, Any, Optional
from pathlib import Path

from langchain_core.documents import Document
from langchain_community.vectorstores import FAISS
from langchain_community.embeddings import HuggingFaceEmbeddings

from knowledge_base.corpus import ALL_DOCUMENTS


CACHE_DIR = Path(__file__).resolve().parent.parent / ".cache"
SIM_INDEX_PATH = CACHE_DIR / "sim_faiss_index"
EVAL_INDEX_PATH = CACHE_DIR / "eval_faiss_index"
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "all-MiniLM-L6-v2")


def get_embeddings() -> HuggingFaceEmbeddings:
    """Initialize embedding model."""
    return HuggingFaceEmbeddings(
        model_name=EMBEDDING_MODEL,
        model_kwargs={"device": "cpu"},
        encode_kwargs={"normalize_embeddings": True},
    )


def build_langchain_documents(raw_docs: List[Dict]) -> List[Document]:
    """Convert raw knowledge base dicts to LangChain Document objects."""
    documents = []
    for doc in raw_docs:
        lc_doc = Document(
            page_content=doc["content"].strip(),
            metadata={**doc["metadata"], "id": doc["id"], "title": doc["title"]},
        )
        documents.append(lc_doc)
    return documents


def _load_or_build(path: Path, docs: List[Document], embeddings, force_rebuild: bool) -> FAISS:
    """Load a cached index only if it matches the current documents and embedding model."""
    fingerprint = hashlib.sha256(json.dumps(
        [EMBEDDING_MODEL] + [[d.page_content, d.metadata] for d in docs], sort_keys=True
    ).encode()).hexdigest()
    marker = path / "fingerprint.txt"

    if not force_rebuild and marker.exists() and marker.read_text() == fingerprint:
        try:
            return FAISS.load_local(str(path), embeddings, allow_dangerous_deserialization=True)
        except Exception:
            pass  # corrupt cache: rebuild below

    store = FAISS.from_documents(docs, embeddings)
    store.save_local(str(path))
    marker.write_text(fingerprint)
    return store


def build_vector_stores(force_rebuild: bool = False) -> tuple:
    """
    Build or load both simulation and evaluation FAISS vector stores.
    Returns (sim_store, eval_store).
    """
    CACHE_DIR.mkdir(exist_ok=True)
    embeddings = get_embeddings()
    all_docs = build_langchain_documents(ALL_DOCUMENTS)

    # Simulation store: everything except playbooks, so coaching guidance never reaches the buyer
    sim_docs = [d for d in all_docs if d.metadata.get("document_type") != "playbook"]
    # Evaluation store: only transcripts and playbooks (comparison benchmarks)
    eval_docs = [d for d in all_docs if d.metadata.get("document_type") in {"transcript", "playbook"}]

    return (
        _load_or_build(SIM_INDEX_PATH, sim_docs, embeddings, force_rebuild),
        _load_or_build(EVAL_INDEX_PATH, eval_docs, embeddings, force_rebuild),
    )


# These filters are never relaxed: a "lost" deal must not be shown as a winning pattern.
STRICT_FILTERS = ("persona", "outcome", "document_type")


class HybridRetriever:
    """
    Hybrid retriever: vector similarity search + metadata filtering.
    Used for both simulation and evaluation retrieval.
    """

    def __init__(self, vector_store: FAISS, top_k: int = 5):
        self.vector_store = vector_store
        self.top_k = top_k

    def retrieve(
        self,
        query: str,
        metadata_filters: Optional[Dict[str, Any]] = None,
        top_k: Optional[int] = None,
        preferences: Optional[Dict[str, str]] = None,
    ) -> List[Document]:
        """
        Retrieve documents using vector similarity, then apply metadata filters.
        Returns top_k most relevant documents after filtering.
        """
        k = top_k or self.top_k
        # The knowledge base is small, so rank all of it and then filter
        candidate_k = max(k, self.vector_store.index.ntotal)
        candidates = self.vector_store.similarity_search(query, k=candidate_k)

        filters = metadata_filters or {}
        strict = {key: v for key, v in filters.items() if key in STRICT_FILTERS}
        candidates = [d for d in candidates if self._matches_filters(d.metadata, strict)]
        filtered = [d for d in candidates if self._matches_filters(d.metadata, filters)]

        # If full filtering returns too few results, relax the non-strict filters
        if len(filtered) < 2:
            filtered = self._partial_match(candidates, filters, k)

        if preferences:  # stable sort keeps similarity order among equal matches
            filtered = sorted(filtered, key=lambda d: -sum(
                d.metadata.get(key) == v for key, v in preferences.items()))

        return filtered[:k]

    def _matches_filters(self, doc_meta: Dict, filters: Dict) -> bool:
        """Check if document metadata matches all filters."""
        for key, value in filters.items():
            doc_val = doc_meta.get(key)
            if doc_val is None:
                continue
            # "all" means no restriction on this field
            if doc_val == "all" or value == "all":
                continue
            if isinstance(value, list):
                if doc_val not in value:
                    return False
            else:
                if doc_val != value:
                    return False
        return True

    def _partial_match(
        self, candidates: List[Document], filters: Dict, k: int
    ) -> List[Document]:
        """Score documents by how many filters they match, return best matches."""
        scored = []
        for doc in candidates:
            score = 0
            for key, value in filters.items():
                doc_val = doc.metadata.get(key)
                if doc_val == "all" or value == "all":
                    score += 0.5
                elif doc_val == value:
                    score += 1
                elif isinstance(value, list) and doc_val in value:
                    score += 1
            scored.append((score, doc))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [doc for _, doc in scored[:k]]

    def retrieve_sim_context(
        self,
        persona: str,
        industry: str,
        deal_size: str,
        stage: str,
        objection_focus: str,
    ) -> List[Document]:
        """
        Simulation-specific retrieval: persona objections, stage challenges,
        industry patterns, historical deal segments.
        """
        query = (
            f"{persona} objections {objection_focus} {industry} {stage} negotiation"
        )
        filters = {
            "persona": persona,
            "industry": [industry, "all"],
        }
        # The corpus labels legal-stage material "risk_assessment" in places
        preferences = {"deal_size": deal_size, "stage": stage}
        docs = self.retrieve(query, filters, top_k=4, preferences=preferences)
        if stage == "legal_review":
            docs = sorted(docs, key=lambda d: d.metadata.get("stage") not in ("legal_review", "risk_assessment"))
        return docs

    def retrieve_eval_context(
        self,
        user_response: str,
        objection_type: str,
        persona: str,
    ) -> Dict[str, List[Document]]:
        """
        Evaluation-specific retrieval: winning patterns, losing patterns,
        strong rebuttals, competitive differentiation.
        """
        win_query = f"successful response {objection_type} {persona} winning rebuttal {user_response}"
        win_filters = {
            "document_type": "transcript",
            "outcome": "won",
            "objection_type": [objection_type, "all"],
        }
        winning_docs = self.retrieve(win_query, win_filters, top_k=3)

        lose_query = f"failed response {objection_type} {persona} losing deal {user_response}"
        lose_filters = {
            "document_type": "transcript",
            "outcome": "lost",
            "objection_type": [objection_type, "all"],
        }
        losing_docs = self.retrieve(lose_query, lose_filters, top_k=2)

        playbook_query = f"best practices {objection_type} objection handling"
        playbook_filters = {"document_type": "playbook", "objection_type": [objection_type, "all"]}
        playbook_docs = self.retrieve(playbook_query, playbook_filters, top_k=2)

        return {
            "winning_patterns": winning_docs,
            "losing_patterns": losing_docs,
            "playbook_guidance": playbook_docs,
        }


def format_retrieved_docs(docs: List[Document], max_chars: int = 2000) -> str:
    """Format retrieved documents into a concise context string."""
    if not docs:
        return "No relevant context found."
    parts = []
    total = 0
    for doc in docs:
        header = f"[{doc.metadata.get('title', 'Document')}]\n"
        room = min(500, max_chars - total - len(header))
        if room < 100:
            break
        entry = header + doc.page_content[:room]
        parts.append(entry)
        total += len(entry)
    return "\n\n---\n\n".join(parts)
