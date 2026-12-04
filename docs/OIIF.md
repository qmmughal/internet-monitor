# Open Internet Incident Format (OIIF) 1.0

OIIF is a JSON format for one connectivity incident: what a monitor observed, the measurements around it, the
suspected causes (kept apart from the facts), how much of the time was actually measured, and what was redacted.
Internet Monitor proposes it so that monitors, help desks and ISPs can exchange incidents. It is a proposal by this
project, **not an established industry standard**, and other tools are welcome to adopt or extend it.

- Schema (JSON Schema draft 2020-12): [`schemas/incident/oiif-1.0.schema.json`](../schemas/incident/oiif-1.0.schema.json)
- Example: [`schemas/incident/examples/internet-outage.json`](../schemas/incident/examples/internet-outage.json)

## Fields

| Field | Required | Meaning |
|---|---|---|
| `schema_version` | yes | `"1.0"` |
| `incident_id` | yes | UUID (hex and dashes, 8–64 characters) |
| `classification` | yes | One of `wifi_disconnect`, `gateway_unreachable`, `internet_outage`, `dns_failure`, `high_dns_latency`, `packet_loss`, `high_latency`, `weak_signal`, `bandwidth_saturation`, `captive_portal`, `routing_change`, `vpn_degradation`, `application_unreachable`, or a producer-specific `x-…` value |
| `state` | yes | `detected`, `investigating`, `ongoing`, `recovered`, `resolved` or `unknown` (monitoring stopped, outcome not known) |
| `severity` | yes | `critical`, `high`, `medium`, `low` |
| `started_at`, `ended_at` | yes | UTC ISO 8601; `ended_at` is `null` while ongoing |
| `evidence` | yes | Observed facts only, each prefixed with its UTC time |
| `hypotheses` | yes | Suspected causes, most likely first, each with `confidence`, `supporting` and `contradicting` evidence, and optionally `next_step`, `remediation`, `repair_ids` |
| `measurements` | yes | Samples from before the start to after the end. Missing values are `null`, never invented. Each has `timestamp` and `mode` (`live`, `estimated`, `simulated`, `unavailable`) |
| `monitoring_coverage` | yes | `samples`, `window_s`, `gaps`. A gap is a time without measurements: neither up nor down |
| `redaction` | yes | `applied` (bool), `policy`, `removed_fields` |
| `source` | yes | `software`, `version`, `platform` of the producer |
| `confidence`, `suspected_root_cause`, `recommended_next_steps`, `baseline`, `peak`, `events`, `affected_interfaces`, `affected_profiles`, `recovery_evidence`, `duration_s`, `exported_at` | no | See the schema |

Producers may add fields. Consumers must ignore fields they do not know.

## Rules for producers

1. Never put a guess in `evidence`. Causes go in `hypotheses`.
2. Never fill a missing measurement. Use `null` and say why in `monitoring_coverage`.
3. Do not count gaps as uptime or downtime.
4. Redact by default: Internet Monitor removes SSIDs, BSSIDs, MAC and IP addresses (except well-known public
   resolvers used as probe targets) and interface names, and records what it removed in `redaction`.

## Tools

```bash
internet-monitor incidents export ID --format json -o incident.json   # OIIF, redacted
internet-monitor incidents export ID --format pdf -o incident.pdf     # readable report (also md, html, csv)
internet-monitor incidents validate incident.json
internet-monitor incidents import incident.json                       # validated first
```

The built-in validator (`internet_monitor/oiif.py`) covers the keywords the schema uses (type, required, enum,
properties, items, additionalProperties, minimum, pattern). Any standard JSON Schema validator can also be used.

## Versioning

A change that only adds optional fields keeps `1.x`. A change to required fields or their meaning moves to `2.0`
with a new schema file; old files stay valid against their own version.
