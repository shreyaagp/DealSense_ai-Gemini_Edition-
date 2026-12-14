# DealSense AI (Gemini Edition)

**Enterprise Sales Intelligence & Negotiation Simulator.** Practise a negotiation against an AI
buyer, then get an evidence-based scorecard.

## Features
- Three buyer personas (CFO, CTO, Procurement), industry and deal-size settings, competitor mode
- Five negotiation stages: Discovery, Technical Review, Negotiation, Legal Review, Closing
- Separate simulation and evaluation retrieval (two FAISS indexes)
- Validated scorecard: score, evidence quote, benchmark comparison, reasoning and improvement

## Stack
Python 3.10+, Streamlit, Google Gemini (`google-genai`), LangChain, FAISS, HuggingFace
embeddings (`all-MiniLM-L6-v2`, runs locally), Pydantic.

## Architecture
| Path | Role |
|---|---|
| `app.py` | Streamlit UI |
| `utils/gemini_client.py` | Shared Gemini client, retries, safe errors |
| `utils/simulation_engine.py` | Buyer replies, objection/stage/sentiment tracking |
| `utils/evaluation_engine.py` | Post-simulation scoring with one retry for bad output |
| `utils/session.py` | Session state |
| `tools/` | The five tools and the scorecard schema |
| `rag/pipeline.py` | Index build, cache and filtered retrieval |

## Setup
1. Create an API key in [Google AI Studio](https://aistudio.google.com/apikey).
2. Install and configure:
```bash
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env              # then paste your key into GEMINI_API_KEY
```
3. Run: `streamlit run app.py`

The first run downloads the embedding model and builds the indexes in `.cache/`.

| Variable | Default | Meaning |
|---|---|---|
| `GEMINI_API_KEY` | none | Required. Never commit it. |
| `GEMINI_MODEL` | `gemini-3.8-flash` | Any Gemini text model your key can use |
| `EMBEDDING_MODEL` | `all-MiniLM-L6-v2` | Local embedding model |
| `MAX_OBJECTIONS` | `6` | Default for the sidebar slider (3 to 10) |

## Workflows
**RAG.** The simulation index holds transcripts, personas and competitor notes. The evaluation
index holds transcripts and playbooks. Persona, outcome and document-type filters are never
relaxed. Indexes rebuild automatically when the corpus or embedding model changes.

**Simulation.** Each rep reply is sent with the conversation history and retrieved context.
Messages are recorded only if Gemini answers. After you answer the last allowed objection, the
buyer gives a final stance and the session ends.

**Evaluation.** The transcript and benchmarks go to Gemini. The JSON is checked for types,
score range and real transcript quotes. A failure shows an error with a retry button.

## Tests
```bash
pip install -r requirements-dev.txt
pytest                                            # mocked, no API credits
RUN_GEMINI_INTEGRATION=1 pytest tests/test_integration.py   # real API, needs a key
```

## Troubleshooting
- **Key missing:** check `.env` is beside `app.py`, then restart.
- **429:** you hit a rate limit or quota. Wait, or try a lighter model.
- **404 model not available:** change `GEMINI_MODEL`.
- **Evaluation failed:** press Retry Evaluation.
- **Force an index rebuild:** delete `.cache/`.

Retrieval and model output are for training practice. The knowledge base is synthetic.
