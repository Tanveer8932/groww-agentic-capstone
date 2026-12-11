"""Investor response loop (Phase 4: implemented; frequency grouping is Phase 6).

* :mod:`.orchestrator` — Agent 1 (deterministic scope first, typed routing decision).
* :mod:`.graph` — the three-agent LangGraph workflow (orchestrator, Agentic RAG, reviewer).
* :mod:`.service` — privacy-safe intake and leased, idempotent queue processing.
* :mod:`.drafts` — terminal candidate → persisted reply draft (awaiting human review).

Semantic question-frequency grouping and the five-question trigger are NOT implemented (Phase 6).
"""
