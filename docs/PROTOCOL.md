# Zoom G3n USB-MIDI protocol (unofficial)

> **Unofficial and reverse-engineered.** This document is not endorsed by or affiliated with ZOOM Corporation.
> It describes behavior observed on a Zoom G3n running **firmware 2.20**, so details may differ on other firmware
> versions or other models. Everything here was derived from observing the pedal's traffic; some fields are
> interpreted by inference and are marked as such. Writing to a pedal can overwrite your patches, so back up first.

The reference implementation is [`g3n/protocol.py`](../g3n/protocol.py); [`tests/test_protocol.py`](../tests/test_protocol.py)
covers the encoding helpers and the patch model offline.

## 1. Transport

The pedal shows up as a class-compliant USB-MIDI device. On Windows both ports are named **ZOOM G Series**. Only one
program can hold the port at a time, so Zoom Guitar Lab must be closed while another client talks to the pedal. A
USB cable without data lines (charge-only) makes the pedal invisible.

All commands below are System Exclusive messages. In the examples the surrounding `F0 ... F7` bytes are shown; most
MIDI libraries (e.g. mido) hand you the bytes *between* `F0` and `F7`.

### Identity

```
request  F0 7E 7F 06 01 F7
reply    F0 7E 00 06 02 52 6E 00 02 00 32 2E 32 30 F7
                        |  |  |  |  |  '-- "2.20" (firmware version, ASCII)
                        |  |  '--'-------- model 0x0002
                        |  '-------------- family 0x6E (Zoom G-series "n" generation)
                        '----------------- manufacturer 0x52 (Zoom)
```

Family `0x6E` plus model `0x0002` gives the model id `0x6E000200` that Guitar Lab uses in its effect catalog
(`AllZDL7_2.lst`).

### Zoom SysEx header

Every Zoom-specific message is `F0 52 00 6E <command> <data...> F7`:

| Byte | Meaning |
|------|---------|
| `52` | Zoom manufacturer id |
| `00` | device id |
| `6E` | model family (G3n) |

The rest of this document writes only `<command> <data...>` after the header.

## 2. Encoding

### 7-bit packing

SysEx data bytes must be below `0x80`, so binary payloads are packed in groups of up to 7 bytes. Each group is
**one high-bit byte followed by up to 7 data bytes**, where each data byte keeps only its low 7 bits. The high-bit
byte carries the stripped MSBs **MSB-first**: the first data byte of the group uses bit 6 of the high-bit byte, the
second bit 5, and so on down to bit 0 for the seventh.

```
data   : 80 00 81 FF
hi     : bit6=1 (80), bit5=0 (00), bit4=1 (81), bit3=1 (FF)  ->  0b1011000 = 0x58
packed : 58 00 00 01 7F
```

A payload of `n` bytes becomes `n + ceil(n / 7)` bytes. The last group may have fewer than 7 data bytes; the receiver
truncates to the length given in the header (stored patches) or to the PTCF length field.

### Multi-byte 7-bit integers

Integers are sent as **little-endian 7-bit bytes**: `to7(v, n) = [(v >> 7*i) & 0x7F for i in range(n)]`. A 2-byte
value covers 0..16383, a 5-byte value covers a full 32 bits.

```
4022 as 2 bytes: 36 1F   (4022 = 0x0FB6 -> low 7 bits 0x36, next 7 bits 0x1F)
70   as 5 bytes: 46 00 00 00 00
```

### CRC

The CRC that protects stored patches is `~crc32(unpacked payload) & 0xFFFFFFFF` (the standard zlib CRC-32 with all bits
inverted), encoded as **5 little-endian 7-bit bytes**.

## 3. Commands

### Editor mode: `50` / `51`

```
F0 52 00 6E 50 F7      editor mode on
F0 52 00 6E 51 F7      editor mode off
```

Each is acknowledged with a reply whose command byte is `00` (`00 00`). The reference client switches editor mode on
when it connects and off when it closes. While editor mode is on, the pedal also *sends* messages when you turn knobs or
switch patches (see "Pedal-originated messages" below).

### Current program: `33`

```
F0 52 00 6E 33 F7
```

The reply is not SysEx but three plain MIDI messages: `CC0 = 0`, `CC32 = bank`, `Program Change = idx`. The patch
number is `bank * 3 + idx` (section 4).

### Current patch (edit buffer): `29` -> `28`

```
request  F0 52 00 6E 29 F7
reply    F0 52 00 6E 28 <packed PTCF> F7
```

The reply carries the edit buffer: the patch as currently heard, including unsaved knob changes. There is **no length
field and no CRC**; the packed bytes run to the end of the message and the unpacked data begins with `PTCF`. If `msg`
is the SysEx body without `F0`/`F7`, the payload is `unpack7(msg[4:])`.

### Stored patch: `09` -> `08`

```
request  F0 52 00 6E 09 00 <bank> <idx> F7
reply    F0 52 00 6E 08 <bank> 00 <idx> <len 2x7bit> <packed PTCF> <crc 5x7bit> F7
```

Example, read patch 7 (bank 2, idx 1):

```
F0 52 00 6E 09 00 02 01 F7
```

`len` is the unpacked payload length (two 7-bit bytes, little-endian). Decode with `payload = unpack7(packed)[:len]`
and verify `from7(crc) == ~crc32(payload) & 0xFFFFFFFF`. In the reply, the three bytes after `08` are `bank 00 idx`
(as observed; the middle byte was always zero).

### Replace the edit buffer: `28`

```
F0 52 00 6E 28 <packed PTCF> F7
```

Sends a whole patch (same framing as the reply to `29`) and replaces the edit buffer. The change is audible
immediately but is **not** in memory yet. Give the pedal about 0.3 s to apply it before reading back.

### Edit one value: `64 03`

```
F0 52 00 6E 64 03 00 <slot> <p> <v0 v1 v2 v3 v4> F7
```

| Field | Meaning |
|-------|---------|
| `slot` | effect slot, 0-based (`0 .. n_fx-1`) |
| `p = 0` | on/off, `v` = 0 or 1 |
| `p = 1` | effect type: `v` is the 28-bit effect id |
| `p >= 2` | effect parameter number `p - 2`, in catalog order; `v` is the raw value |
| `v` | the value as **5 little-endian 7-bit bytes** |

Examples:

```
slot 2 off:                    F0 52 00 6E 64 03 00 02 00 00 00 00 00 00 F7
slot 4 param #3 (p=5) = 70:    F0 52 00 6E 64 03 00 04 05 46 00 00 00 00 F7
slot 4 param #0 (p=2) = 4022:  F0 52 00 6E 64 03 00 04 02 36 1F 00 00 00 F7
```

The pedal does not reply; read the edit buffer (`29`) to verify. Changing the effect type (`p = 1`) takes a moment to
settle, so wait about 0.2 s before the next command. The pedal does not appear to reject out-of-range values at this
level, so a client should range-check against the effect catalog (0..max per parameter) before sending.

### Store a patch: `45`

```
F0 52 00 6E 45 00 00 <bank> 00 <idx> 00 <len 2x7bit> <packed PTCF> <crc 5x7bit> F7
```

Header bytes: `45 00 00 bank 00 idx 00`, then `len` (2 x 7-bit), the packed payload, and the CRC (5 x 7-bit). This writes the
payload into memory slot `bank/idx`, in the same framing the pedal uses for its own auto-save notification (below). Read
the slot back with `09` to verify. Example prefix for patch 149 (bank 49 = `31`, idx 2):

```
F0 52 00 6E 45 00 00 31 00 02 00 <len lo> <len hi> <packed ...> <crc x5> F7
```

### Pedal-originated messages (editor mode on)

* **Knob turns and toggles:** the pedal sends the same `64 03 00 <slot> <p> <v 5x7bit>` message as the host would.
* **Auto-save:** with AUTO SAVE enabled, the pedal writes edits of the current patch back to memory when you switch
  patches, and announces it with a `45` message in exactly the layout above
  (`45 00 00 <..> <len> <packed PTCF> <crc>`). Practical consequence: **any edit of the edit buffer may become permanent**
  when the patch is switched.

### Patch select

Plain MIDI, no SysEx:

```
CC0  = 0
CC32 = bank   (0..49)
Program Change = idx   (0..2)
```

## 4. Patch addressing

There are **150 patches = 50 banks x 3**. The patch `number = bank * 3 + idx`:

| number | bank | idx |
|-------:|-----:|----:|
| 0 | 0 | 0 |
| 1 | 0 | 1 |
| 3 | 1 | 0 |
| 149 | 49 | 2 |

`09`, `45`, CC32 and Program Change all use `bank` and `idx` this way.

## 5. PTCF patch payload

The unpacked payload is a binary structure, little-endian throughout:

| Offset | Size | Field |
|-------:|-----:|-------|
| `0x00` | 4 | magic `"PTCF"` |
| `0x04` | 4 | total payload length (u32) |
| `0x08` | 4 | version (u32) |
| `0x0C` | 4 | `n_fx`: number of effect slots (u32) |
| `0x10` | 4 | target (u32; not interpreted) |
| `0x14` | 6 | not interpreted |
| `0x1A` | 10 | patch name, ASCII, space padded (an unused patch is named `Empty`) |
| `0x24` | 4 x `n_fx` | effect id list, one u32 per slot |
| ... | | chunks: `TXJ1`, `TXE1`, `EDTB`, `PPRM` |

Each chunk is `<4-char tag> <u32 length> <data>`. `TXJ1` and `TXE1` appear to hold text (patch description) and `PPRM`
holds additional per-patch data; neither is interpreted by this project. The editable part is `EDTB`.

### EDTB

`EDTB` has **24 bytes per slot** (192 bits). Read each record as one little-endian 192-bit integer `v`:

| Bits | Field |
|------|-------|
| 0 | on (1) / off (0) |
| 1..28 | effect id (28 bits) |
| 29 | not interpreted (preserved when writing) |
| 30..89 | params 1..5, **12 bits each**, starting at bit 30: `(v >> (30 + 12*j)) & 0xFFF`, `j = 0..4` |
| 90.. | params 6.., **8 bits each**, starting at bit 90: `(v >> (90 + 8*j)) & 0xFF`, `j = 0..` |

So parameter indices 0-4 can hold up to 4095 and indices 5 and up up to 255. The client implementation reads 13 parameters
per slot. Bits that are not interpreted must be preserved when rewriting a slot. The effect id is mirrored in the id list
at `0x24`; a writer must update both.

### Special effect ids

| Id | Meaning |
|----|---------|
| `0x00000000` | empty slot |
| `0x00000001` | linked: the slot is occupied by the previous slot's effect (amps and other two-slot effects); cannot be edited on its own |
| `0x0F000010` | seen in some patches, not in the effect catalog; treated as unknown and not edited |

All other ids come from the effect catalog (for example `0x06000150`).

## 6. Typical sequences

Read a stored patch: `50` (once) -> `09 00 bank idx` -> unpack, check the CRC -> parse PTCF.

Edit the current sound: `29` (read buffer, learn slot contents) -> `64 03 ...` (edit) -> `29` (verify). To persist, either
switch patches (AUTO SAVE) or store with `45`.

Create a patch in memory: select the target patch, `28` the new payload into the edit buffer, read it back with `29`, then
`45` into the slot and read back with `09`.

## 7. How it was found

1. **USB MIDI capture.** With the pedal in editor mode, traffic was captured while turning knobs and toggling effects.
   Each knob turn produced a small `64 03` message, which gave the value format and parameter numbering. Requesting
   patches produced the `09`/`08`, `29`/`28` and `45` messages.
2. **Payload structure.** Unpacking the 7-bit data revealed the `PTCF` container. Comparing the same patch before and
   after changing a single parameter located the `EDTB` bits (the 12-bit versus 8-bit split).
3. **Effect library.** Zoom Guitar Lab keeps the effect library in a local cache (`cache/AllZDL7_2.lst` plus one `.zd2`
   file per effect). These supply effect ids, parameter names, maxima and defaults, which let parameter indices be
   mapped to `EDTB` fields. `tools/build_catalog.py` builds a local catalog from those files; the catalog is not
   distributed with this project.
4. **Verification.** Every write path (`64 03`, `28`, `45`) was checked by reading the data back from the pedal.

## 8. Open questions

* Meaning of the `target` field and of the unused bytes in the PTCF header.
* Contents of `PPRM` and of the uninterpreted `EDTB` bits.
* Whether other Zoom "n" or "Four" models use the same layout with a different model byte after `52 00`. Captures welcome.
