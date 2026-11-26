"""Zoom G3n USB-MIDI protocol (firmware 2.20), reverse-engineered.

SysEx header: F0 52 00 6E ... F7  (Zoom, device 00, model family 0x6E).

Commands (host -> pedal):
    50                      editor mode on   (reply: 00 00)
    51                      editor mode off  (reply: 00 00)
    33                      current program  (reply: CC0=0, CC32=bank, PC=idx)
    29                      current patch    (reply: 28 <packed PTCF>)
    09 00 <bank> <idx>      stored patch     (reply: 08 <bank> 00 <idx> <len 2x7bit> <packed PTCF> <crc 5x7bit>)
    28 <packed PTCF>        replace edit buffer with a whole patch
    64 03 00 <slot> <p> <v 5x7bit>   edit one value in the edit buffer:
                            p=0 on/off, p=1 effect type id, p=2.. effect parameters (in catalog order)
Pedal -> host (editor mode): the same 64 03 messages when knobs turn, and
    45 00 00 <..> <len> <packed PTCF> <crc>   when it auto-saves a patch.
Patch select: CC0=0, CC32=bank (0..49), Program Change idx (0..2). 150 patches = 50 banks x 3.

Packing: 7-bit groups, 1 high-bit byte then 7 data bytes, the first data byte takes bit 6.
CRC (stored patches): ~crc32(unpacked payload), as 5 little-endian 7-bit bytes.

PTCF payload: "PTCF" len:u32 ver:u32 n_fx:u32 target:u32 ... name[10]@0x1A  ids[n_fx]:u32@0x24
    then chunks TXJ1, TXE1, EDTB (24 bytes per slot), PPRM.
EDTB slot record (little-endian 192-bit int): bit0 on, bits1..28 effect id,
    params 1..5: 12 bits each from bit 30; params 6..: 8 bits each from bit 90.
"""
from __future__ import annotations

import time
import zlib
from dataclasses import dataclass, field

import mido

HDR = [0x52, 0x00, 0x6E]
BANKS, PER_BANK = 50, 3
N_PATCHES = BANKS * PER_BANK


# ---------- encoding helpers ----------

def unpack7(data: bytes) -> bytes:
    out = bytearray()
    for i in range(0, len(data), 8):
        hi = data[i]
        for k, b in enumerate(data[i + 1:i + 8]):
            out.append(b | (0x80 if hi & (1 << (6 - k)) else 0))
    return bytes(out)


def pack7(data: bytes) -> bytes:
    out = bytearray()
    for i in range(0, len(data), 7):
        chunk = data[i:i + 7]
        hi = 0
        for k, b in enumerate(chunk):
            if b & 0x80:
                hi |= 1 << (6 - k)
        out.append(hi)
        out.extend(b & 0x7F for b in chunk)
    return bytes(out)


def to7(value: int, n: int = 5) -> list[int]:
    return [(value >> (7 * i)) & 0x7F for i in range(n)]


def from7(data) -> int:
    return sum((b & 0x7F) << (7 * i) for i, b in enumerate(data))


def crc7(payload: bytes) -> list[int]:
    return to7((~zlib.crc32(payload)) & 0xFFFFFFFF, 5)


def patch_number(bank: int, idx: int) -> int:
    return bank * PER_BANK + idx


def bank_idx(n: int) -> tuple[int, int]:
    if not 0 <= n < N_PATCHES:
        raise ValueError(f"patch number must be 0..{N_PATCHES - 1}")
    return divmod(n, PER_BANK)


# ---------- patch model ----------

@dataclass
class Slot:
    on: bool
    effect_id: int
    params: list[int]  # raw values, catalog order


@dataclass
class Patch:
    payload: bytearray
    slots: list[Slot] = field(default_factory=list)

    @classmethod
    def parse(cls, payload: bytes) -> "Patch":
        if payload[:4] != b"PTCF":
            raise ValueError("not a PTCF patch")
        p = cls(bytearray(payload))
        p.slots = [p._read_slot(k) for k in range(p.n_fx)]
        return p

    @property
    def n_fx(self) -> int:
        return int.from_bytes(self.payload[12:16], "little")

    @property
    def name(self) -> str:
        return self.payload[0x1A:0x24].decode("latin1").rstrip()

    @name.setter
    def name(self, value: str) -> None:
        raw = value.encode("ascii", "replace")[:10].ljust(10, b" ")
        self.payload[0x1A:0x24] = raw

    def _edtb(self) -> int:
        i = self.payload.find(b"EDTB")
        if i < 0:
            raise ValueError("EDTB chunk missing")
        return i + 8

    def _read_slot(self, k: int) -> Slot:
        off = self._edtb() + 24 * k
        v = int.from_bytes(self.payload[off:off + 24], "little")
        params = [(v >> (30 + 12 * j)) & 0xFFF for j in range(5)] + [(v >> (90 + 8 * j)) & 0xFF for j in range(8)]
        return Slot(bool(v & 1), (v >> 1) & ((1 << 28) - 1), params)

    def write_slot(self, k: int, slot: Slot) -> None:
        """Write a slot back into EDTB and the id list (keeps bits this model does not use)."""
        off = self._edtb() + 24 * k
        v = int.from_bytes(self.payload[off:off + 24], "little")
        v &= ~((1 << 29) - 1)
        v |= int(slot.on) | ((slot.effect_id & ((1 << 28) - 1)) << 1)
        for j, val in enumerate(slot.params[:13]):
            if j < 5:
                sh, w = 30 + 12 * j, 12
            else:
                sh, w = 90 + 8 * (j - 5), 8
            if val >= (1 << w):
                raise ValueError(f"param {j + 1} value {val} does not fit {w} bits")
            v = (v & ~(((1 << w) - 1) << sh)) | (val << sh)
        self.payload[off:off + 24] = v.to_bytes(24, "little")
        self.payload[0x24 + 4 * k:0x28 + 4 * k] = slot.effect_id.to_bytes(4, "little")
        self.slots[k] = slot


# ---------- device ----------

class G3n:
    def __init__(self, port_hint: str = "ZOOM"):
        ins = [n for n in mido.get_input_names() if port_hint.upper() in n.upper()]
        outs = [n for n in mido.get_output_names() if port_hint.upper() in n.upper()]
        if not ins or not outs:
            raise ConnectionError(
                "Zoom G3n MIDI port not found. Check the USB data cable, power, and close Guitar Lab "
                f"(ports seen: in={mido.get_input_names()}, out={mido.get_output_names()})")
        self.inp = mido.open_input(ins[0])
        self.out = mido.open_output(outs[0])
        self.port_names = (ins[0], outs[0])
        self.incoming: list[bytes] = []  # pedal-originated sysex seen while waiting (e.g. 45 auto-save)
        self._request([0x50], 0x00)

    def close(self) -> None:
        try:
            self._request([0x51], 0x00, timeout=0.5)
        finally:
            self.inp.close()
            self.out.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # low level
    def _send(self, body: list[int]) -> None:
        self.out.send(mido.Message("sysex", data=HDR + list(body)))

    def _collect(self, seconds: float) -> list[mido.Message]:
        got, end = [], time.time() + seconds
        while time.time() < end:
            got.extend(self.inp.iter_pending())
            time.sleep(0.003)
        for m in got:
            if m.type == "sysex":
                self.incoming.append(bytes(m.data))
        del self.incoming[:-200]
        return got

    def _request(self, body: list[int], want_cmd: int, timeout: float = 1.5) -> bytes | None:
        for m in self.inp.iter_pending():
            if m.type == "sysex":
                self.incoming.append(bytes(m.data))
        self._send(body)
        end = time.time() + timeout
        while time.time() < end:
            for m in self.inp.iter_pending():
                if m.type != "sysex":
                    continue
                d = bytes(m.data)
                if len(d) > 3 and d[:3] == bytes(HDR) and d[3] == want_cmd:
                    del self.incoming[:-200]
                    return d
                self.incoming.append(d)
            time.sleep(0.003)
        return None

    # high level
    def current_program(self) -> int:
        for m in self.inp.iter_pending():
            pass
        self._send([0x33])
        bank = idx = None
        end = time.time() + 1.0
        while time.time() < end and idx is None:
            for m in self.inp.iter_pending():
                if m.type == "control_change" and m.control == 32:
                    bank = m.value
                elif m.type == "program_change":
                    idx = m.program
            time.sleep(0.003)
        if idx is None:
            raise TimeoutError("no program reply")
        return patch_number(bank or 0, idx)

    def select(self, n: int) -> None:
        bank, idx = bank_idx(n)
        self.out.send(mido.Message("control_change", control=0, value=0))
        self.out.send(mido.Message("control_change", control=32, value=bank))
        self.out.send(mido.Message("program_change", program=idx))
        time.sleep(0.25)

    def read_current(self) -> Patch:
        r = self._request([0x29], 0x28)
        if r is None:
            raise TimeoutError("no reply to current-patch request")
        return Patch.parse(unpack7(r[4:]))

    def read_stored(self, n: int) -> tuple[Patch, bytes]:
        bank, idx = bank_idx(n)
        r = self._request([0x09, 0x00, bank, idx], 0x08)
        if r is None:
            raise TimeoutError(f"no reply for patch {n}")
        length = r[7] | (r[8] << 7)
        payload = unpack7(r[9:-5])[:length]
        if from7(r[-5:]) != from7(crc7(payload)):
            raise ValueError(f"CRC mismatch on patch {n}")
        return Patch.parse(payload), r

    def write_current(self, patch: Patch) -> None:
        self._send([0x28] + list(pack7(bytes(patch.payload))))
        time.sleep(0.3)

    def set_value(self, slot: int, param: int, value: int) -> None:
        self._send([0x64, 0x03, 0x00, slot, param] + to7(value))
        time.sleep(0.08)

    def set_on(self, slot: int, on: bool) -> None:
        self.set_value(slot, 0, int(on))

    def set_effect(self, slot: int, effect_id: int) -> None:
        self.set_value(slot, 1, effect_id)
        time.sleep(0.2)

    def set_param(self, slot: int, index: int, value: int) -> None:
        """index is 0-based in catalog order."""
        self.set_value(slot, 2 + index, value)

    def store(self, n: int, patch: Patch, verify: bool = True) -> None:
        """Write a whole patch into memory slot n (0..149) with command 45, then read it back."""
        bank, idx = bank_idx(n)
        payload = bytes(patch.payload)
        body = [0x45, 0x00, 0x00, bank, 0x00, idx, 0x00] + to7(len(payload), 2) + list(pack7(payload)) + crc7(payload)
        self._send(body)
        self._collect(0.6)
        if verify:
            stored, _ = self.read_stored(n)
            if bytes(stored.payload[:16]) != payload[:16] or stored.name != patch.name or \
                    [(s.on, s.effect_id, s.params) for s in stored.slots] != [(s.on, s.effect_id, s.params) for s in patch.slots]:
                raise IOError(f"store verification failed for patch {n}")
