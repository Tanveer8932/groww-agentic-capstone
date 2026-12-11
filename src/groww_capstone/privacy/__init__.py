"""Privacy service (implemented, Phase 2).

* :mod:`groww_capstone.privacy.detector` — detection, redaction, nested validation.
* :mod:`groww_capstone.privacy.guards` — the seven boundary guards and ``SanitizedText``.

Import guards from ``groww_capstone.privacy.guards`` directly (kept out of this ``__init__`` to
avoid an import cycle with the logger, which itself uses the detector).
"""

from groww_capstone.privacy.detector import (
    DetectionReport,
    PiiCategory,
    PrivacyService,
    RedactionResult,
    default_service,
)

__all__ = ["DetectionReport", "PiiCategory", "PrivacyService", "RedactionResult", "default_service"]
