"""Agentic RAG over the official corpus (Phase 3).

* :mod:`~groww_capstone.rag.scope` — deterministic facts-only scope routing.
* :mod:`~groww_capstone.rag.planner` — structured retrieval plans and bounded refinements.
* :mod:`~groww_capstone.rag.grading` — deterministic evidence grading.
* :mod:`~groww_capstone.rag.drafting` / :mod:`~groww_capstone.rag.grounding` — grounded draft
  candidates and their citation/number/condition validation.
* :mod:`~groww_capstone.rag.canonical` — read-only approved-explainer lookup interface.
* :mod:`~groww_capstone.rag.graph` — the bounded LangGraph subgraph (composable into Phase 4).
"""
