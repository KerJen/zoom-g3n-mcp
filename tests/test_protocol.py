"""Offline tests for g3n.protocol (no MIDI hardware needed)."""
import random
import struct
import sys
import zlib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from g3n.protocol import (  # noqa: E402
    N_PATCHES, Patch, Slot, bank_idx, crc7, from7, pack7, patch_number, to7, unpack7)


# ---------- 7-bit packing ----------

@pytest.mark.parametrize("n", [0, 1, 6, 7, 8, 13, 14, 15, 100, 257])
def test_pack7_roundtrip_random(n):
    rng = random.Random(n)
    data = bytes(rng.randrange(256) for _ in range(n))
    packed = pack7(data)
    assert all(b < 0x80 for b in packed), "packed bytes must be 7-bit clean"
    assert unpack7(packed)[:n] == data


def test_pack7_layout_msb_first():
    # first data byte takes bit 6 of the high-bit byte
    assert pack7(bytes([0x80])) == bytes([0b1000000, 0x00])
    assert pack7(bytes([0x00, 0x81])) == bytes([0b0100000, 0x00, 0x01])
    assert len(pack7(bytes(8))) == 10  # 8 bytes -> two groups: (1+7) + (1+1)


def test_to7_from7():
    assert to7(0) == [0] * 5
    assert to7(0x7F) == [0x7F, 0, 0, 0, 0]
    assert to7(128) == [0, 1, 0, 0, 0]
    assert to7(4022, 2) == [4022 & 0x7F, 4022 >> 7]
    for v in (0, 1, 127, 128, 4022, 0xFFFFFFF, 0xFFFFFFFF):
        assert from7(to7(v)) == v


def test_crc7_is_inverted_crc32():
    payload = b"PTCF" + bytes(range(60))
    expect = (~zlib.crc32(payload)) & 0xFFFFFFFF
    assert from7(crc7(payload)) == expect
    assert len(crc7(payload)) == 5 and all(b < 0x80 for b in crc7(payload))


# ---------- addressing ----------

def test_bank_idx_roundtrip():
    for n in range(N_PATCHES):
        bank, idx = bank_idx(n)
        assert 0 <= bank < 50 and 0 <= idx < 3
        assert patch_number(bank, idx) == n
    assert bank_idx(0) == (0, 0)
    assert bank_idx(149) == (49, 2)


@pytest.mark.parametrize("n", [-1, N_PATCHES, 1000])
def test_bank_idx_range_errors(n):
    with pytest.raises(ValueError):
        bank_idx(n)


# ---------- PTCF patch ----------

def make_payload(name="TestPatch", ids=(0x01000010, 0x06000150), n_fx=2) -> bytes:
    body = bytearray(0x24)
    body[0:4] = b"PTCF"
    body[8:12] = struct.pack("<I", 1)        # version
    body[12:16] = struct.pack("<I", n_fx)    # n_fx
    body[16:20] = struct.pack("<I", 0x6E)    # target
    body[0x1A:0x24] = name.encode("ascii").ljust(10, b" ")
    for i in ids:
        body += struct.pack("<I", i)
    edtb = bytearray()
    for k in range(n_fx):
        v = 1 | (ids[k] << 1)
        edtb += v.to_bytes(24, "little")
    body += b"EDTB" + struct.pack("<I", len(edtb)) + edtb
    body[4:8] = struct.pack("<I", len(body))
    return bytes(body)


def test_parse_basic():
    p = Patch.parse(make_payload())
    assert p.n_fx == 2
    assert p.name == "TestPatch"
    assert [s.effect_id for s in p.slots] == [0x01000010, 0x06000150]
    assert all(s.on for s in p.slots)
    assert all(len(s.params) == 13 and not any(s.params) for s in p.slots)


def test_parse_rejects_non_ptcf():
    with pytest.raises(ValueError):
        Patch.parse(b"XXXX" + bytes(60))


def test_name_setter():
    p = Patch.parse(make_payload())
    p.name = "Shoegaze"
    assert p.name == "Shoegaze"
    assert bytes(p.payload[0x1A:0x24]) == b"Shoegaze  "
    p.name = "ABCDEFGHIJKLMNOP"  # truncated to 10
    assert p.name == "ABCDEFGHIJ"
    assert len(p.payload) == len(make_payload())


def test_write_slot_roundtrip_12bit_and_8bit():
    p = Patch.parse(make_payload())
    params = [4022, 0, 1, 4095, 77, 5, 100, 255, 0, 1, 2, 3, 4]
    p.write_slot(1, Slot(False, 0x0900_00A0, params))
    q = Patch.parse(bytes(p.payload))
    s = q.slots[1]
    assert s.on is False
    assert s.effect_id == 0x090000A0
    assert s.params == params
    assert int.from_bytes(q.payload[0x28:0x2C], "little") == 0x090000A0  # id list updated
    # neighbour slot untouched
    assert q.slots[0].effect_id == 0x01000010 and q.slots[0].on


def test_write_slot_preserves_other_slot_bytes():
    p = Patch.parse(make_payload())
    before = bytes(p.payload)
    p.write_slot(0, Slot(True, 0x01000010, [0] * 13))
    assert bytes(p.payload) == before


@pytest.mark.parametrize("index,value", [(0, 4096), (4, 5000), (5, 256), (12, 1000)])
def test_write_slot_out_of_range(index, value):
    p = Patch.parse(make_payload())
    params = [0] * 13
    params[index] = value
    with pytest.raises(ValueError):
        p.write_slot(0, Slot(True, 0x01000010, params))
