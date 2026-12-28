# SPDX-License-Identifier: MIT
"""The pixel checks behind hil-test.py --overlay."""

import importlib.util
import struct
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "hil-test.py"
spec = importlib.util.spec_from_file_location("hil_test", SCRIPT)
hil = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hil)

TEXT = bytes([235, 222, 217, 0])  # BGRX
WAVEFORM = bytes([213, 123, 58, 0])


def xwd(rows: list[list[bytes]], colors: int = 2) -> bytes:
    header = [0] * 25
    header[0], header[4], header[5] = 104, len(rows[0]), len(rows)
    header[11], header[12], header[19] = 32, len(rows[0]) * 4, colors
    return struct.pack(">25I", *header) + b"name" + bytes(12 * colors) + b"".join(b"".join(row) for row in rows)


def ink(*rows: str) -> set[tuple[int, int]]:
    return {(x, y) for y, row in enumerate(rows) for x, char in enumerate(row) if char == "#"}


def test_text_pixels_ignore_the_waveform() -> None:
    blank = bytes(4)
    assert hil.text_pixels(xwd([[blank, WAVEFORM, blank], [blank, blank, TEXT]])) == {(2, 1)}


def test_text_pixels_reject_another_format() -> None:
    dump = bytearray(xwd([[TEXT]]))
    dump[44:48] = struct.pack(">I", 24)
    with pytest.raises(ValueError, match="32-bit"):
        hil.text_pixels(bytes(dump))


@pytest.mark.parametrize(("rows", "count"), [
    (("",), 0),
    (("## ## ##", "## ## ##"), 1),
    (("## #  ##", "#  ## ##"), 3),
    (("## ##", "", "##"), 1),
])
def test_glyph_shapes_counts_distinct_shapes(rows: tuple[str, ...], count: int) -> None:
    assert len(hil.glyph_shapes(ink(*rows))) == count
