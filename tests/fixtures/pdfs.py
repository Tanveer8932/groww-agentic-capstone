"""Minimal SYNTHETIC PDF builder for offline tests (text layer, one Helvetica font).

Invented content only; never real financial information.
"""

from __future__ import annotations


def _esc(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def make_pdf(pages: list[list[str]]) -> bytes:
    objects: list[bytes] = []
    n_pages = len(pages)
    font_id = 3 + 2 * n_pages
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(n_pages))
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {n_pages} >>".encode())
    for i, lines in enumerate(pages):
        content_id = 4 + 2 * i
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {content_id} 0 R"
            f" /Resources << /Font << /F1 {font_id} 0 R >> >> >>".encode())
        ops = ["BT", "/F1 10 Tf", "40 750 Td", "14 TL"]
        for line in lines:
            ops.append(f"({_esc(line)}) Tj T*")
        ops.append("ET")
        stream = "\n".join(ops).encode("latin-1")
        objects.append(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream
                       + b"\nendstream")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
            .encode())
    return bytes(out)


FILLER = ["This synthetic key information memorandum describes an invented scheme for tests."] * 12

#: A synthetic KIM: the expense statement sits on page 2, with both plans and a stop phrase.
KIM_PAGES = [
    ["SYNTHETIC KEY INFORMATION MEMORANDUM", "Synthetic Alpha Fund", *FILLER],
    ["14. Load Structure", "Exit Load: as per the scheme page.",
     "15. Recurring Expenses",
     "Actual expenses (inclusive of GST on Management fees and additional TER) for the previous",
     "financial year ended March 31, 2026 (Audited):",
     "- Regular Plan: 1.20% p.a.",
     "- Direct Plan: 0.50% p.a.",
     "Direct Plan under the Scheme shall have a lower expense ratio than Regular Plan.",
     "16. Past performance of the scheme", "Returns since inception 19.30%", *FILLER],
]
