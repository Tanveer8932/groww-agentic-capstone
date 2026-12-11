"""Weekly feedback loop.

Implemented (Phase 2): :mod:`.ingestion` (privacy-safe CSV import) and :mod:`.windows`
(historical/live IST review periods, sufficiency checks).

Implemented (Phase 5, offline deterministic; Groq path fake-tested only): :mod:`.selection`,
:mod:`.themes` (Theme Clustering Agent), :mod:`.confusion`, :mod:`.quotes`, :mod:`.actions`,
:mod:`.pulse` (Weekly Pulse Agent), :mod:`.explainer` (Canonical Explainer Agent), :mod:`.reviewer`
(independent weekly reviewer), :mod:`.graph` (bounded LangGraph to the approval gate),
:mod:`.service` (run lifecycle), :mod:`.previews`, :mod:`.views`, :mod:`.runtime`.

Planned: repeated-investor-question section (Phase 6), approval and delivery (Phase 7).
"""
