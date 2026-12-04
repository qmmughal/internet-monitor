"""Open Internet Incident Format (OIIF) 1.0: export, validate, redact, import.

The schema is ``schemas/incident/oiif-1.0.schema.json`` (installed as
``internet_monitor/schemas/incident/``). OIIF is a format proposed by this
project for exchanging connectivity incidents between tools; it is not an
established industry standard.

Validation uses a small built-in validator that covers exactly the keywords
the schema uses (see ``SUPPORTED_KEYWORDS``), so no extra dependency is needed.
"""

from __future__ import annotations

import copy
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, List, Optional

from .incidents import iso, timeline

SCHEMA_FILE = "oiif-1.0.schema.json"
SUPPORTED_KEYWORDS = {"$schema", "$id", "title", "description", "type", "required", "enum", "properties", "items",
                      "additionalProperties", "minimum", "pattern", "examples"}

MEASUREMENT_FIELDS = ("timestamp", "mode", "connected", "signal_dbm", "signal_mode", "gateway_ms", "gateway_loss_pct",
                      "internet_ms", "dns_ms", "rx_bps", "tx_bps", "iface_type", "probed")

_IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_IPV6 = re.compile(r"\b(?:[0-9a-fA-F]{1,4}:){2,7}[0-9a-fA-F]{1,4}\b")
_MAC = re.compile(r"\b(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}\b")
PUBLIC_RESOLVERS = {"1.1.1.1", "8.8.8.8", "1.0.0.1", "8.8.4.4", "9.9.9.9"}  # targets, not user data


def schema_dir() -> Path:
    here = Path(__file__).resolve().parent
    for candidate in (here.parent / "schemas" / "incident", here / "schemas" / "incident"):
        if (candidate / SCHEMA_FILE).is_file():
            return candidate
    return here / "schemas" / "incident"


def load_schema() -> dict:
    with open(schema_dir() / SCHEMA_FILE, encoding="utf-8") as fh:
        return json.load(fh)


# ── validator ─────────────────────────────────────────────────────

_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}


def _is_type(value: Any, t: str) -> bool:
    if t == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if t == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, _TYPES[t])


def validate(doc: Any, schema: Optional[dict] = None, path: str = "$") -> List[str]:
    """Return a list of human-readable errors; empty means valid."""
    schema = load_schema() if schema is None else schema
    errors: List[str] = []
    unknown = set(schema) - SUPPORTED_KEYWORDS
    if unknown:
        return [f"{path}: schema uses unsupported keyword(s) {sorted(unknown)}"]
    types = schema.get("type")
    if types is not None:
        tl = types if isinstance(types, list) else [types]
        if not any(_is_type(doc, t) for t in tl):
            return [f"{path}: expected {' or '.join(tl)}, got {type(doc).__name__}"]
    if "enum" in schema and doc not in schema["enum"]:
        errors.append(f"{path}: {doc!r} is not one of {schema['enum']}")
    if "pattern" in schema and isinstance(doc, str) and not re.search(schema["pattern"], doc):
        errors.append(f"{path}: {doc!r} does not match the required pattern")
    if "minimum" in schema and _is_type(doc, "number") and doc < schema["minimum"]:
        errors.append(f"{path}: {doc} is below the minimum {schema['minimum']}")
    if isinstance(doc, dict):
        for key in schema.get("required", []):
            if key not in doc:
                errors.append(f"{path}: missing required field '{key}'")
        props = schema.get("properties", {})
        for key, value in doc.items():
            if key in props:
                errors.extend(validate(value, props[key], f"{path}.{key}"))
            elif schema.get("additionalProperties") is False:
                errors.append(f"{path}: unexpected field '{key}'")
    if isinstance(doc, list) and "items" in schema:
        for i, item in enumerate(doc):
            errors.extend(validate(item, schema["items"], f"{path}[{i}]"))
    return errors


# ── redaction ─────────────────────────────────────────────────────

def redact_text(text: str) -> str:
    text = _MAC.sub("[mac]", text)
    text = _IPV4.sub(lambda m: m.group(0) if m.group(0) in PUBLIC_RESOLVERS else "[ip]", text)
    return _IPV6.sub("[ip]", text)


def redact(doc: dict) -> dict:
    """Remove identifiers: SSIDs, BSSIDs, MAC and IP addresses, interface names. Measurements are kept."""
    out = copy.deepcopy(doc)
    removed = set(out.get("redaction", {}).get("removed_fields", []))

    def walk(v: Any) -> Any:
        if isinstance(v, str):
            return redact_text(v)
        if isinstance(v, list):
            return [walk(x) for x in v]
        if isinstance(v, dict):
            res = {}
            for k, x in v.items():
                if k in ("ssid", "bssid", "from_bssid", "to_bssid", "from_ssid", "to_ssid", "mac", "ip",
                         "local_ip", "gateway"):
                    removed.add(k)
                    continue
                res[k] = walk(x)
            return res
        return v

    out = walk(out)
    for i in out.get("affected_interfaces", []):
        if i.get("name"):
            i["name"] = None
            removed.add("affected_interfaces.name")
    out["redaction"] = {"applied": True, "policy": "standard: identifiers removed, measurements kept",
                        "removed_fields": sorted(removed)}
    return out


# ── export / import ───────────────────────────────────────────────

def build(inc: dict, history=None, pre_s: float = 300, post_s: float = 300, redacted: bool = True,
          now: Optional[float] = None) -> dict:
    """Turn an incident into an OIIF document, with the measurement window around it."""
    doc = {k: v for k, v in inc.items() if not k.endswith("_ts") and k not in ("observations", "sample_count")}
    doc["evidence"] = list(inc.get("observations", []))
    doc["measurements"] = []
    doc["events"] = []
    if history is not None:
        tl = timeline(inc, history, pre_s, post_s, now)
        doc["measurements"] = [{k: s.get(k) for k in MEASUREMENT_FIELDS} for s in tl["samples"]]
        doc["events"] = [{"timestamp": e.get("timestamp") or iso(e["ts"]), "type": e["type"],
                          "detail": e.get("detail")} for e in tl["events"]]
        doc["measurement_window"] = {"from": tl["from"], "to": tl["to"], "pre_s": pre_s, "post_s": post_s}
    doc["redaction"] = {"applied": False, "policy": "none", "removed_fields": []}
    doc["exported_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return redact(doc) if redacted else doc


def _parse_ts(text: Optional[str]) -> Optional[float]:
    if not text:
        return None
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def to_incident(doc: dict) -> dict:
    """Validate an OIIF document and convert it to the internal incident shape (for import)."""
    errors = validate(doc)
    if errors:
        raise ValueError("not a valid OIIF 1.0 document: " + "; ".join(errors[:5]))
    inc = copy.deepcopy(doc)
    inc["started_ts"] = _parse_ts(doc["started_at"])
    inc["ended_ts"] = _parse_ts(doc.get("ended_at"))
    inc["observations"] = list(doc.get("evidence", []))
    inc.setdefault("sample_count", len(doc.get("measurements", [])))
    inc["imported"] = True
    return inc
