"""Phase 8 user-interface support for the Streamlit dashboard "Groww Support Intelligence".

* :mod:`groww_capstone.ui.readmodels` — Streamlit-free, read-only query helpers (dashboard metrics,
  integration health, evaluation catalogue, source registry view, approval listings). Parameterized
  SELECT statements only; nothing here writes to the database or calls the network.
* :mod:`groww_capstone.ui.components` — reusable Streamlit rendering helpers (page header, status
  labels, metric cards, citations, findings, data-origin labels, safe errors).

Business rules stay in the existing services (approval, delivery, canonical reuse, weekly and
investor loops); the UI only displays their results and calls their public methods.
"""
