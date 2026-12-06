"""Shared fixtures: the example design and a tiny generated PDF."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"
HAS_PDFTOTEXT = shutil.which("pdftotext") is not None


def make_pdf(path: Path, pages: list[list[str]]) -> Path:
    """Write a minimal valid PDF with one Helvetica text line per string on each page."""
    objects: list[bytes] = []
    page_ids = [4 + 2 * index for index in range(len(pages))]
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = " ".join(f"{number} 0 R" for number in page_ids)
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode())
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for index, lines in enumerate(pages):
        content = (
            "BT /F1 12 Tf 72 720 Td 14 TL "
            + " ".join(
                "(" + line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ") '" for line in lines
            )
            + " ET"
        )
        stream = content.encode("latin-1")
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> "
            f"/Contents {page_ids[index] + 1} 0 R >>".encode()
        )
        objects.append(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(bytes(out))
    return path


@pytest.fixture
def datasheet(tmp_path: Path) -> Path:
    return make_pdf(
        tmp_path / "xmpl-4.pdf",
        [
            [
                "XMPL-4 pin functions",
                "1 VIN Supply input",
                "2 GND Ground",
                "3 EN I Enable input",
                "4 VOUT Regulated output",
            ],
            ["Electrical characteristics", "VOUT 3.3 V typ", "Dropout 1.0 C 0.8 V"],
        ],
    )


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A copy of the example design in a fresh directory."""
    target = tmp_path / "project"
    shutil.copytree(EXAMPLES, target)
    return target
