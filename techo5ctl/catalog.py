"""Entity info -> catalog rows, and value validation against a catalog entry."""
from __future__ import annotations

import math

from .levels import annotate
from .sections import is_protected, section_for

SETTING_KINDS = ("switch", "number", "select", "text")
STEP_TOLERANCE = 1e-6


def upsert_from_entities(db, model: str, entities: list[dict]) -> None:
    """Store every entity (settings and buttons) for `model`, with its computed section and protected flag."""
    for e in entities:
        key = e.get("key")
        if not key:
            continue
        meta = dict(e)
        meta["section"] = section_for(key)
        meta["protected"] = is_protected(key)
        db.put_catalog(model, key, meta)


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def validate(meta: dict, value) -> tuple[bool, str]:
    kind = meta.get("kind")
    if kind == "switch":
        return (True, "") if isinstance(value, bool) else (False, "expected true or false")
    if kind == "number":
        if not _is_num(value):
            return False, "expected a number"
        lo, hi, step = meta.get("min"), meta.get("max"), meta.get("step")
        if lo is not None and value < lo - STEP_TOLERANCE:
            return False, f"below minimum {lo}"
        if hi is not None and value > hi + STEP_TOLERANCE:
            return False, f"above maximum {hi}"
        if step:
            base = lo if lo is not None else 0.0
            n = (value - base) / step
            if abs(n - round(n)) * step > max(STEP_TOLERANCE, step * 1e-4):
                return False, f"not on the {step} step grid"
        return True, ""
    if kind == "select":
        opts = meta.get("options") or []
        return (True, "") if value in opts and isinstance(value, str) else (False, "not one of the options")
    if kind == "text":
        if not isinstance(value, str):
            return False, "expected text"
        mx = meta.get("max_length")
        if mx and len(value) > mx:
            return False, f"longer than {mx} characters"
        return True, ""
    return False, f"kind {kind!r} is not a setting"


def merged_meta(per_model: dict[str, dict]) -> dict:
    """One meta for a key several models have: the first model's, with a select's options joined over
    all models (first model's order, then each other model's new options). A select's options differ
    per model when they are the device's own (wake words sent to some devices only), and a value valid
    on any model is accepted for a scope (scopes.validate_for_scope), so every option is offered."""
    models = sorted(per_model)
    meta = dict(per_model[models[0]])
    if meta.get("kind") == "select":
        opts: list = []
        for m in models:
            if per_model[m].get("kind") == "select":
                opts += [o for o in per_model[m].get("options") or [] if o not in opts]
        meta["options"] = opts
    return meta


def catalog_for_api(db, model: str | None = None) -> list[dict]:
    """Settings only (buttons are actions). One row per key; meta merged over the models (merged_meta),
    `models` lists all."""
    out = []
    for key, per_model in sorted(db.catalog(model).items()):
        models = sorted(per_model)
        meta = merged_meta(per_model)
        if meta.get("kind") not in SETTING_KINDS:
            continue
        meta = annotate(key, meta)
        out.append({"key": key, "section": meta["section"], "meta": meta,
                    "models": models, "protected": is_protected(key)})
    return out
