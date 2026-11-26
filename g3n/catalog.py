"""Effect catalog (data/g3n_effects.json) and patch -> dict formatting."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from .protocol import Patch, Slot

ROOT = Path(__file__).resolve().parent.parent
CATALOG_PATH = ROOT / "data" / "g3n_effects.json"

EMPTY_ID = 0x00000000
LINKED_ID = 0x00000001
MAX_PARAMS = 13


class UserError(Exception):
    """Invalid request (bad argument, unsafe operation). Never retried."""


def _trim_params(params: list[dict]) -> list[dict]:
    """Cut a param list at the first repeat of its own name sequence (Gt GEQ 7 lists 8 params twice)."""
    names = [p["name"] for p in params]
    for k in range(2, len(names) // 2 + 1):
        if names[k:2 * k] == names[:k]:
            params = params[:k]
            break
    if len(params) == 1 and params[0]["name"].startswith("ut_"):  # Output VP garbage
        return []
    return params[:MAX_PARAMS]


class Effect:
    def __init__(self, raw: dict):
        self.type_id = int(raw["type_id"], 16)
        self.name = raw["name"]
        self.group = raw.get("group", "")
        self.description = " ".join(raw.get("description", "").split())
        plist = _trim_params(raw.get("params", []))
        if raw["name"] == "Output VP":
            plist = []
        self.params = [
            {
                "name": p["name"],
                "long_name": p.get("long_name") or p["name"],
                "max": int(p["max"]),
                "default": p.get("default"),
                "explanation": " ".join((p.get("explanation") or "").split()),
            }
            for p in plist
        ]

    @property
    def hex_id(self) -> str:
        return f"0x{self.type_id:08X}"

    def summary(self) -> dict:
        return {
            "name": self.name,
            "group": self.group,
            "type_id": self.hex_id,
            "description": self.description[:120],
            "params": [f"{p['name']}(0-{p['max']})" for p in self.params],
        }

    def full(self) -> dict:
        return {
            "name": self.name,
            "group": self.group,
            "type_id": self.hex_id,
            "description": self.description,
            "params": [
                {"index": i, "name": p["name"], "long_name": p["long_name"], "max": p["max"],
                 "default": p["default"], "explanation": p["explanation"]}
                for i, p in enumerate(self.params)
            ],
        }

    def find_param(self, key) -> int:
        """Resolve a param by 0-based index or by name/long_name (case-insensitive). Returns index."""
        if isinstance(key, str):
            k = key.strip().lower()
            hits = [i for i, p in enumerate(self.params) if p["name"].lower() == k]
            if not hits:
                hits = [i for i, p in enumerate(self.params) if p["long_name"].lower() == k]
            if len(hits) == 1:
                return hits[0]
            if len(hits) > 1:
                raise UserError(f"Param name '{key}' is ambiguous in {self.name}; use an index in {hits}.")
            if k.lstrip("-").isdigit():
                key = int(k)
            else:
                raise UserError(f"{self.name} has no param '{key}'. Params: "
                                + ", ".join(f"{i}={p['name']}" for i, p in enumerate(self.params)))
        if not 0 <= key < len(self.params):
            raise UserError(f"{self.name} has {len(self.params)} params (index 0..{len(self.params) - 1}); got {key}.")
        return key

    def check_value(self, index: int, value: int) -> int:
        p = self.params[index]
        if isinstance(value, bool) or not isinstance(value, int):
            raise UserError(f"Value for {self.name}.{p['name']} must be an integer, got {value!r}.")
        if not 0 <= value <= p["max"]:
            raise UserError(f"{self.name}.{p['name']}: value {value} out of range 0..{p['max']}.")
        return value


@lru_cache(maxsize=1)
def _load() -> tuple[list[Effect], dict[int, Effect]]:
    if not CATALOG_PATH.is_file():
        raise UserError(
            "Effect catalog not found. Install Zoom Guitar Lab, connect the pedal once so it downloads "
            "effects, then run: python tools/build_catalog.py")
    raw = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))["effects"]
    effects = [Effect(e) for e in raw]
    return effects, {e.type_id: e for e in effects}


def all_effects() -> list[Effect]:
    return _load()[0]


def effect_by_id(type_id: int) -> Effect | None:
    return _load()[1].get(type_id)


def find_effect(query: str) -> Effect:
    """Exact name (case-insensitive), type_id string, else unique substring; raises UserError with candidates."""
    q = query.strip()
    if q.lower().startswith("0x"):
        try:
            e = effect_by_id(int(q, 16))
        except ValueError:
            e = None
        if e:
            return e
        raise UserError(f"No effect with type_id {q}.")
    ql = q.lower()
    effects = all_effects()
    exact = [e for e in effects if e.name.lower() == ql]
    if len(exact) == 1:
        return exact[0]
    subs = exact or [e for e in effects if ql in e.name.lower()]
    if len(subs) == 1:
        return subs[0]
    if not subs:
        raise UserError(f"No effect matches '{query}'. Use search_effects to browse.")
    raise UserError(f"'{query}' is ambiguous; candidates: "
                    + ", ".join(f"{e.name} ({e.hex_id})" for e in subs[:25]))


def search(query: str | None, group: str | None) -> list[Effect]:
    out = all_effects()
    if group:
        g = group.strip().lower()
        out = [e for e in out if e.group.lower() == g] or [e for e in out if g in e.group.lower()]
    if query:
        ql = query.strip().lower()
        exact = [e for e in out if e.name.lower() == ql]
        if exact:
            return exact
        out = [e for e in out if ql in e.name.lower() or ql in e.description.lower()]
    return out


def groups() -> list[str]:
    return sorted({e.group for e in all_effects()})


# ---------- patch formatting ----------

def slot_effect_name(slot: Slot) -> str:
    if slot.effect_id == EMPTY_ID:
        return "(empty)"
    if slot.effect_id == LINKED_ID:
        return "(linked to previous slot)"
    e = effect_by_id(slot.effect_id)
    return e.name if e else f"unknown 0x{slot.effect_id:08X}"


def chain(patch: Patch) -> list[str]:
    out = []
    for s in patch.slots:
        if s.effect_id in (EMPTY_ID, LINKED_ID):
            continue
        e = effect_by_id(s.effect_id)
        out.append(e.name if e else f"unknown 0x{s.effect_id:08X}")
    return out


def slot_dict(k: int, slot: Slot) -> dict:
    d = {"slot": k, "on": slot.on, "effect": slot_effect_name(slot), "type_id": f"0x{slot.effect_id:08X}"}
    if slot.effect_id in (EMPTY_ID, LINKED_ID):
        return d
    e = effect_by_id(slot.effect_id)
    if e is None:
        d["group"] = None
        d["raw_params"] = list(slot.params)
        return d
    d["group"] = e.group
    d["params"] = [
        {"index": i, "name": p["name"], "value": slot.params[i], "max": p["max"], "explanation": p["explanation"]}
        for i, p in enumerate(e.params)
    ]
    return d


def patch_dict(patch: Patch, number: int | None) -> dict:
    return {"number": number, "name": patch.name, "slots": [slot_dict(k, s) for k, s in enumerate(patch.slots)]}


def position(n: int) -> dict:
    return {"number": n, "bank": n // 3 + 1, "position": n % 3 + 1}
