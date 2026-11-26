"""MCP server (stdio) for editing Zoom G3n patches over USB MIDI."""
from __future__ import annotations

import json
import sys
import threading
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mcp.server.mcpserver import MCPServer  # noqa: E402

from g3n import catalog as cat  # noqa: E402
from g3n.catalog import UserError  # noqa: E402
from g3n.protocol import G3n, N_PATCHES, Patch, Slot, unpack7  # noqa: E402

ROOT = Path(__file__).resolve().parent
BACKUPS = ROOT / "backups"

mcp = MCPServer(
    "zoom-g3n",
    instructions=(
        "Edit Zoom G3n guitar pedal patches over USB MIDI. Guitar Lab must be closed. "
        "Slots are 0-based. Values are raw pedal integers (see each param's max). "
        "AUTO SAVE is on: edits to the current patch can persist when the pedal switches patches."
    ),
)

# ---------- connection management ----------

_lock = threading.RLock()
_dev: G3n | None = None


class VerifyError(Exception):
    """Pedal read-back did not match what was written. Never retried."""


def _close() -> None:
    global _dev
    d, _dev = _dev, None
    if d is not None:
        try:
            d.close()
        except Exception:
            pass


def _run(fn):
    """Run fn(dev) on the lazily opened connection; on MIDI errors reconnect once and retry."""
    global _dev
    with _lock:
        last = None
        for attempt in range(2):
            try:
                if _dev is None:
                    _dev = G3n()
                return fn(_dev)
            except (UserError, VerifyError):
                raise
            except Exception as e:  # MIDI / timeout / port errors
                last = e
                _close()
        if isinstance(last, ConnectionError):
            raise RuntimeError(f"Cannot reach the Zoom G3n: {last}") from None
        raise RuntimeError(
            f"MIDI communication with the Zoom G3n failed ({type(last).__name__}: {last}). "
            "Check the USB data cable and that Guitar Lab is closed.") from None


def _num(n) -> int:
    if isinstance(n, bool) or not isinstance(n, int) or not 0 <= n < N_PATCHES:
        raise UserError(f"Patch number must be an integer 0..{N_PATCHES - 1}.")
    return n


def _slot_idx(patch: Patch, slot) -> int:
    if isinstance(slot, bool) or not isinstance(slot, int) or not 0 <= slot < len(patch.slots):
        raise UserError(f"Slot must be an integer 0..{len(patch.slots) - 1} (0-based).")
    return slot


def _editable(patch: Patch, k: int) -> cat.Effect:
    s = patch.slots[k]
    if s.effect_id == cat.EMPTY_ID:
        raise UserError(f"Slot {k} is empty; use set_effect to put an effect there.")
    if s.effect_id == cat.LINKED_ID:
        raise UserError(f"Slot {k} is linked to the previous slot (two-slot effect); edit slot {k - 1}.")
    e = cat.effect_by_id(s.effect_id)
    if e is None:
        raise UserError(f"Slot {k} holds an unknown effect (0x{s.effect_id:08X}); cannot edit it safely.")
    return e


def _ts() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def _entry(n: int, patch: Patch, raw: bytes) -> dict:
    return {"n": n, "name": patch.name, "raw": raw.hex()}


def _write_backup_file(path: Path, entries: list[dict]) -> None:
    BACKUPS.mkdir(exist_ok=True)
    path.write_text(json.dumps({"model": "G3n", "fw": "2.20", "layout": "bank3", "patches": entries}, indent=1),
                    encoding="utf-8")


def _payload_of(raw: bytes) -> bytes:
    return unpack7(raw[9:-5])[:raw[7] | (raw[8] << 7)]


def _auto_backup(dev: G3n, n: int) -> str | None:
    """Save the target slot's current raw data if it is not empty. Returns the file path."""
    cur, raw = dev.read_stored(n)
    if cur.name == "Empty":
        return None
    path = BACKUPS / f"auto_{_ts()}_patch{n}.json"
    _write_backup_file(path, [_entry(n, cur, raw)])
    return str(path)


def _cur_summary(dev: G3n) -> dict:
    p = dev.read_current()
    return {"name": p.name, "chain": cat.chain(p)}


# ---------- tools ----------

@mcp.tool()
def g3n_status() -> dict:
    """Connection status: MIDI ports, current patch (number, bank 1-based, position 1..3), its name and effect chain."""
    def f(dev):
        n = dev.current_program()
        d = cat.position(n)
        d.update(_cur_summary(dev))
        d["ports"] = list(dev.port_names)
        return d
    return _run(f)


@mcp.tool()
def list_patches(include_empty: bool = False) -> list[dict]:
    """List stored patches 0..149: number, bank (1-based), position (1..3), name, effect chain. Empty patches skipped by default. Takes several seconds."""
    def f(dev):
        out = []
        for n in range(N_PATCHES):
            p, _ = dev.read_stored(n)
            if p.name == "Empty" and not include_empty:
                continue
            d = cat.position(n)
            d.update(name=p.name, chain=cat.chain(p))
            out.append(d)
        return out
    return _run(f)


@mcp.tool()
def get_patch(number: int | None = None) -> dict:
    """Full patch details. number=None reads the current edit buffer (may differ from stored), else stored patch 0..149. Per slot (0-based): on, effect, group, type_id, params [{index,name,value,max,explanation}]."""
    if number is not None:
        _num(number)

    def f(dev):
        if number is None:
            n = dev.current_program()
            return cat.patch_dict(dev.read_current(), n) | {"source": "edit buffer"}
        return cat.patch_dict(dev.read_stored(number)[0], number) | {"source": "stored"}
    return _run(f)


@mcp.tool()
def select_patch(number: int) -> dict:
    """Switch the pedal to patch 0..149. AUTO SAVE: pending edits to the previous patch may be saved to it when switching."""
    _num(number)

    def f(dev):
        dev.select(number)
        now = dev.current_program()
        if now != number:
            raise VerifyError(f"Pedal reports patch {now} after selecting {number}.")
        return cat.position(number) | _cur_summary(dev)
    return _run(f)


@mcp.tool()
def set_param(slot: int, param: str | int, value: int) -> dict:
    """Set one effect parameter in the CURRENT patch (edit buffer). slot is 0-based. param is a name (case-insensitive, short or long catalog name) or a 0-based index. value is a raw integer 0..max (e.g. delay Time up to 4022; values above ~4000 are tempo-sync codes). Verified by read-back. AUTO SAVE: the edit may persist when the patch is switched."""
    def f(dev):
        p = dev.read_current()
        k = _slot_idx(p, slot)
        e = _editable(p, k)
        i = e.find_param(param)
        e.check_value(i, value)
        dev.set_param(k, i, value)
        got = dev.read_current().slots[k]
        if got.effect_id != p.slots[k].effect_id or got.params[i] != value:
            raise VerifyError(f"Read-back mismatch: wrote {value}, pedal has {got.params[i]} "
                              f"for slot {k} {e.name}.{e.params[i]['name']}.")
        return {"slot": k, "effect": e.name, "param": e.params[i]["name"], "index": i,
                "previous": p.slots[k].params[i], "value": got.params[i], "max": e.params[i]["max"], "verified": True}
    return _run(f)


@mcp.tool()
def set_effect_enabled(slot: int, enabled: bool) -> dict:
    """Turn the effect in a slot (0-based) on/off in the CURRENT patch. Linked/empty slots are rejected. Verified by read-back. AUTO SAVE may persist the change."""
    def f(dev):
        p = dev.read_current()
        k = _slot_idx(p, slot)
        e = _editable(p, k)
        dev.set_on(k, enabled)
        got = dev.read_current().slots[k]
        if got.on != enabled:
            raise VerifyError(f"Read-back mismatch: slot {k} on={got.on}, expected {enabled}.")
        return {"slot": k, "effect": e.name, "on": got.on, "previous": p.slots[k].on, "verified": True}
    return _run(f)


@mcp.tool()
def set_effect(slot: int, effect: str, params: dict[str, int] | None = None, enabled: bool | None = None) -> dict:
    """Change the effect type in a slot (0-based) of the CURRENT patch. effect: catalog name (case-insensitive exact, else unique substring) or type_id like '0x06000150'. Optional params {name_or_index: raw value} are applied after the change (validated 0..max first); optional enabled sets on/off. Amps/cabs may occupy two slots (second shows as linked) - check the result. The catalog lists every effect Guitar Lab offers for the G3n, but the pedal stores only part of them: an effect that is not installed reads back with all parameters at 0 and is reported as an error. Verified by read-back. AUTO SAVE may persist the change."""
    def f(dev):
        e = cat.find_effect(effect)
        p = dev.read_current()
        k = _slot_idx(p, slot)
        s = p.slots[k]
        if s.effect_id == cat.LINKED_ID:
            raise UserError(f"Slot {k} is linked to the previous slot; change slot {k - 1} instead.")
        todo = []
        for key, v in (params or {}).items():
            i = e.find_param(key)
            todo.append((i, e.check_value(i, v)))
        dev.set_effect(k, e.type_id)
        for i, v in todo:
            dev.set_param(k, i, v)
        if enabled is not None:
            dev.set_on(k, enabled)
        after = dev.read_current()
        got = after.slots[k]
        if got.effect_id != e.type_id:
            raise VerifyError(f"Read-back mismatch: slot {k} has {cat.slot_effect_name(got)}, expected {e.name}.")
        n_p = len(e.params)
        if n_p and all(v == 0 for v in got.params[:n_p]) and any(p["default"] for p in e.params):
            raise VerifyError(
                f"{e.name} reads back with every parameter at 0: it is most likely not installed on the pedal "
                "(the G3n holds only part of the catalog). Install it with Zoom Guitar Lab or choose another "
                f"effect. Slot {k} now holds this silent effect; set another effect there.")
        for i, v in todo:
            if got.params[i] != v:
                raise VerifyError(f"Read-back mismatch: {e.name}.{e.params[i]['name']} is {got.params[i]}, expected {v}.")
        if enabled is not None and got.on != enabled:
            raise VerifyError(f"Read-back mismatch: slot {k} on={got.on}, expected {enabled}.")
        return {"previous_effect": cat.slot_effect_name(s), "slot": cat.slot_dict(k, got),
                "chain": cat.chain(after), "verified": True}
    return _run(f)


@mcp.tool()
def search_effects(query: str | None = None, group: str | None = None) -> dict:
    """Search the effect catalog (166 effects) by name/description substring and/or group (e.g. DYNAMICS, MODULATION). Returns compact entries with param names and max. An exact name match returns full details with explanations. No query/group: lists group names and all effects."""
    hits = cat.search(query, group)
    if query and len(hits) == 1 and hits[0].name.lower() == query.strip().lower():
        return {"count": 1, "effects": [hits[0].full()]}
    return {"count": len(hits), "groups": cat.groups(), "effects": [e.summary() for e in hits]}


@mcp.tool()
def rename_patch(name: str) -> dict:
    """Rename the CURRENT edit buffer (max 10 ASCII chars). Not written to memory until store_patch or the pedal's AUTO SAVE (patch switch)."""
    if len(name) > 10 or not name.isascii() or not name.strip():
        raise UserError("Name must be 1..10 ASCII characters.")

    def f(dev):
        p = dev.read_current()
        old = p.name
        p.name = name
        dev.write_current(p)
        got = dev.read_current().name
        if got != name.rstrip():
            raise VerifyError(f"Read-back mismatch: name is '{got}', expected '{name}'.")
        return {"previous": old, "name": got, "verified": True, "stored": False}
    return _run(f)


def _guard_and_backup(dev: G3n, n: int, overwrite: bool) -> str | None:
    cur, _ = dev.read_stored(n)
    if cur.name != "Empty" and not overwrite:
        raise UserError(f"Patch {n} ('{cur.name}') is not empty; pass overwrite=True to replace it "
                        "(its current data will be backed up to backups/auto_*.json first).")
    return _auto_backup(dev, n)


@mcp.tool()
def store_patch(number: int, overwrite: bool = False) -> dict:
    """Store the CURRENT edit buffer into memory slot 0..149 and verify by read-back. Refuses a non-empty target (name != 'Empty') unless overwrite=True; an overwritten patch is first saved to backups/auto_<timestamp>_patch<n>.json."""
    _num(number)

    def f(dev):
        backup = _guard_and_backup(dev, number, overwrite)
        patch = dev.read_current()
        try:
            dev.store(number, patch, verify=True)
        except OSError as e:
            raise VerifyError(str(e)) from None
        stored, _ = dev.read_stored(number)
        return cat.position(number) | {"name": stored.name, "chain": cat.chain(stored),
                                       "auto_backup": backup, "verified": True}
    return _run(f)


@mcp.tool()
def backup_all() -> dict:
    """Read all 150 stored patches and save backups/g3n_all_patches_<timestamp>.json. Returns the file, count and non-empty patch names."""
    def f(dev):
        entries, names = [], []
        for n in range(N_PATCHES):
            p, raw = dev.read_stored(n)
            entries.append(_entry(n, p, raw))
            if p.name != "Empty":
                names.append(f"{n}: {p.name}")
        path = BACKUPS / f"g3n_all_patches_{_ts()}.json"
        _write_backup_file(path, entries)
        return {"file": str(path), "count": len(entries), "non_empty": names}
    return _run(f)


def _load_backup(backup_file: str | None) -> tuple[Path, list[dict]]:
    if backup_file:
        path = Path(backup_file)
        if not path.is_absolute():
            path = BACKUPS / path
    else:
        files = sorted(BACKUPS.glob("g3n_all_patches_*.json"))
        if not files:
            raise UserError("No backups/g3n_all_patches_*.json found; run backup_all first.")
        path = files[-1]
    if not path.is_file():
        raise UserError(f"Backup file not found: {path}")
    return path, json.loads(path.read_text(encoding="utf-8"))["patches"]


@mcp.tool()
def restore_patch(number: int, backup_file: str | None = None) -> dict:
    """Restore patch `number` (0..149) from a backup file (default: latest backups/g3n_all_patches_*.json; a name is resolved inside backups/). The backup entry with the same number is used (a single-entry backup such as auto_*.json is used as-is). This OVERWRITES the slot; its current non-empty content is first saved to backups/auto_*.json. Verified by read-back."""
    _num(number)
    path, entries = _load_backup(backup_file)
    match = [e for e in entries if e["n"] == number] or (entries if len(entries) == 1 else [])
    if not match:
        raise UserError(f"Backup {path.name} has no entry for patch {number}.")
    payload = _payload_of(bytes.fromhex(match[0]["raw"]))
    patch = Patch.parse(payload)

    def f(dev):
        backup = _auto_backup(dev, number)
        try:
            dev.store(number, patch, verify=True)
        except OSError as e:
            raise VerifyError(str(e)) from None
        stored, _ = dev.read_stored(number)
        if bytes(stored.payload) != payload:
            raise VerifyError(f"Stored payload of patch {number} differs from the backup.")
        return cat.position(number) | {"name": stored.name, "chain": cat.chain(stored), "from": path.name,
                                       "auto_backup": backup, "verified": True}
    return _run(f)


@mcp.tool()
def disconnect() -> dict:
    """Close the MIDI connection so another program (e.g. Guitar Lab) can use the pedal. Reconnects automatically on the next tool call."""
    with _lock:
        was = _dev is not None
        _close()
    return {"disconnected": True, "was_connected": was}


if __name__ == "__main__":
    mcp.run("stdio")
