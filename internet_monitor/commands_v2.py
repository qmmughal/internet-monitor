"""CLI for 2.0 features: incidents, readiness, repairs, background service, database, doctor.

These commands read the local database directly, so they work whether or not
``serve`` is running. Every command supports ``--json``. Exit codes: 0 ok,
1 problem found, 2 usage error, 3 data unavailable.
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import config
from .cli import EXIT_OK, EXIT_PROBLEM, EXIT_UNAVAILABLE, EXIT_USAGE, emit_json, out, safe, table

SEV = {"critical": "red", "high": "red", "medium": "yellow", "low": "cyan"}
STATE = {"detected": "yellow", "ongoing": "red", "recovered": "green", "resolved": "green", "unknown": "dim"}


def _window(text: str) -> int:
    from .commands import _window_seconds
    return _window_seconds(text)


def _store(must_exist: bool = True):
    """Open the configured database, or None (with a message) when it does not exist yet."""
    from .storage import Store, default_path

    cfg = config.load()
    path = Path(cfg["storage"]["path"] or default_path())
    if must_exist and not path.exists():
        out(f"[yellow]No database yet at {safe(path)}.[/yellow] Run [bold]internet-monitor serve[/bold] "
            "(or install the background service) to start recording.")
        return None
    return Store(path, retention_days=cfg["storage"]["retention_days"], max_mb=cfg["storage"]["max_mb"])


def _local(ts: Optional[float]) -> str:
    return "—" if ts is None else datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def _dur(s) -> str:
    if s is None:
        return "—"
    s = int(s)
    return f"{s // 3600}h{s % 3600 // 60:02d}m" if s >= 3600 else f"{s // 60}m{s % 60:02d}s"


# ── incidents ────────────────────────────────────────────────────

def cmd_incidents(args) -> int:
    action = args.action
    if action in ("validate", "import"):
        return _incident_file(args)
    st = _store()
    if st is None:
        return EXIT_UNAVAILABLE
    try:
        if action == "list":
            since = time.time() - _window(args.window)
            items = st.incidents(since, args.limit, args.kind)
            if args.json:
                emit_json({"incidents": items})
                return EXIT_OK
            if not items:
                out(f"[green]No incidents recorded in the last {safe(args.window)}.[/green]")
                return EXIT_OK
            rows = [[i["incident_id"][:8], _local(i["started_ts"]), _dur(i.get("duration_s")),
                     f"[{SEV.get(i['severity'], 'white')}]{safe(i['title'])}[/]",
                     f"[{STATE.get(i['state'], 'white')}]{i['state']}[/]",
                     safe((i.get("suspected_root_cause") or "—")[:60])] for i in items]
            table("Network Black Box incidents", ["ID", "Started", "Duration", "Incident", "State", "Most likely cause"],
                  rows)
            out("[dim]Show one: internet-monitor incidents show ID · export: incidents export ID --format md[/dim]")
            return EXIT_OK
        inc = _find(st, args.id)
        if inc is None:
            out(f"[red]No incident matches {safe(args.id)}.[/red]")
            return EXIT_USAGE
        if action == "show":
            if args.json:
                emit_json(inc)
                return EXIT_OK
            _show(inc)
            return EXIT_OK
        from .history import History
        h = History(max_samples=10)
        h.store = st
        cfg = config.load()["incidents"]
        if action == "export":
            from . import oiif, reports
            doc = oiif.build(inc, h, cfg["pre_window_s"], cfg["post_window_s"], redacted=not args.no_redact)
            body, _, ext = reports.render(doc, args.format)
            if args.output:
                Path(args.output).write_bytes(body)
                out(f"[green]✓ Wrote {safe(args.output)}[/green]"
                    + ("" if not args.no_redact else " [yellow](NOT redacted: contains network names)[/yellow]"))
            else:
                sys.stdout.write(body.decode("utf-8"))
            return EXIT_OK
        if action == "replay":
            from .incidents import timeline
            tl = timeline(inc, h, cfg["pre_window_s"], cfg["post_window_s"])
            if args.json:
                emit_json(tl)
                return EXIT_OK
            _replay(inc, tl)
            return EXIT_OK
    finally:
        st.close()
    return EXIT_USAGE


def _find(st, prefix: str) -> Optional[dict]:
    if len(prefix) >= 32:
        return st.incident(prefix)
    rows = st.query("SELECT id FROM incidents WHERE id LIKE ? LIMIT 2", (prefix.replace("%", "") + "%",))
    return st.incident(rows[0]["id"]) if len(rows) == 1 else None


def _show(inc: dict) -> None:
    out(f"[bold]{safe(inc['title'])}[/bold]  [dim]{inc['incident_id']}[/dim]")
    out(f"  {_local(inc['started_ts'])} → {_local(inc.get('ended_ts')) if inc.get('ended_ts') else 'ongoing'}"
        f"  ({_dur(inc.get('duration_s'))}) · state [{STATE.get(inc['state'], 'white')}]{inc['state']}[/] · "
        f"severity {inc['severity']}")
    out("\n[bold]Observed[/bold]")
    for o in inc.get("observations") or ["(no individual observations)"]:
        out(f"  • {safe(o)}")
    out("\n[bold]Suspected causes[/bold] [dim](not proven)[/dim]")
    for h in inc.get("hypotheses") or []:
        out(f"  [{'green' if h['confidence'] == 'high' else 'yellow'}]{h['confidence']:>6}[/] {safe(h['cause'])}")
        for x in h.get("supporting") or []:
            out(f"         [green]+[/green] {safe(x)}")
        for x in h.get("contradicting") or []:
            out(f"         [red]−[/red] {safe(x)}")
        if h.get("next_step"):
            out(f"         → {safe(h['next_step'])}")
        if h.get("repair_ids"):
            out(f"         [dim]repairs: {', '.join(h['repair_ids'])} (internet-monitor repair prepare ID)[/dim]")
    cov = inc.get("monitoring_coverage") or {}
    out(f"\n[dim]Coverage: {cov.get('samples', '?')} samples, {len(cov.get('gaps') or [])} monitoring gap(s).[/dim]")


def _replay(inc: dict, tl: dict) -> None:
    start, end = inc["started_ts"], inc.get("ended_ts")
    rows = []
    for s in tl["samples"]:
        mark = "[red]●[/red]" if start <= s["ts"] and (end is None or s["ts"] < end) else " "
        rows.append([mark, _local(s["ts"])[11:], str(s.get("signal_dbm") or "—"), str(s.get("gateway_ms") or "—"),
                     str(s.get("gateway_loss_pct") if s.get("gateway_loss_pct") is not None else "—"),
                     str(s.get("internet_ms") or ("[red]fail[/red]" if s.get("probed") else "—")),
                     str(s.get("dns_ms") or ("[red]fail[/red]" if s.get("probed") else "—"))])
    table(f"Replay: {inc['title']} (● = during the incident)",
          ["", "Time", "Signal dBm", "Router ms", "Loss %", "Internet ms", "DNS ms"], rows)
    for e in tl["events"]:
        out(f"  [cyan]event[/cyan] {_local(e['ts'])} {safe(e.get('detail') or e['type'])}")
    for g in tl["gaps"]:
        out(f"  [dim]gap {_local(g['start'])} → {_local(g['end'])}: no measurements ({safe(g.get('reason'))})[/dim]")


def _incident_file(args) -> int:
    from . import oiif
    try:
        with open(args.file, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError) as exc:
        out(f"[red]Cannot read {safe(args.file)}: {safe(exc)}[/red]")
        return EXIT_USAGE
    errors = oiif.validate(doc)
    if args.action == "validate":
        if args.json:
            emit_json({"valid": not errors, "errors": errors})
        elif errors:
            out("[red]✗ Not a valid OIIF 1.0 document:[/red]")
            for e in errors[:30]:
                out(f"  • {safe(e)}")
        else:
            out("[green]✓ Valid OIIF 1.0 document.[/green]")
        return EXIT_PROBLEM if errors else EXIT_OK
    if errors:
        out(f"[red]✗ Refused: {len(errors)} validation error(s). Run `incidents validate` for details.[/red]")
        return EXIT_PROBLEM
    st = _store(must_exist=False)
    st.put_incident(oiif.to_incident(doc))
    st.close()
    out(f"[green]✓ Imported incident {safe(doc['incident_id'])}.[/green]")
    return EXIT_OK


# ── readiness ────────────────────────────────────────────────────

def cmd_readiness(args) -> int:
    from . import readiness
    profiles = readiness.load_profiles()
    if args.list:
        rows = [[p["id"], safe(p["name"]), p.get("category") or "", p.get("origin", "")]
                for p in profiles.values() if not p.get("invalid")]
        if args.json:
            emit_json({"profiles": list(profiles.values())})
        else:
            table("Application profiles", ["ID", "Name", "Category", "Origin"], rows)
            out(f"[dim]Custom profiles: put JSON files in {safe(readiness.user_dir())}[/dim]")
        return EXIT_OK
    st = _store(must_exist=False) if config.load()["storage"]["enabled"] else None
    try:
        res = readiness.check(args.profile or None, store=st, profiles=profiles)
    except readiness.ProfileError as exc:
        out(f"[red]{safe(exc)}[/red] — see: internet-monitor readiness --list")
        return EXIT_USAGE
    finally:
        if st is not None:
            st.close()
    if args.json:
        emit_json(res)
    else:
        colour = {"ready": "green", "degraded": "yellow", "not_ready": "red", "unknown": "dim"}
        rows = [[safe(r["name"]), f"[{colour[r['status']]}]{r['status'].replace('_', ' ')}[/]",
                 "—" if r["score"] is None else str(r["score"]),
                 "—" if r["measured"]["latency_ms"] is None else f"{r['measured']['latency_ms']} ms",
                 "—" if r["measured"]["jitter_ms"] is None else f"{r['measured']['jitter_ms']} ms",
                 safe("; ".join(r["failed_required"] + r["failed_optional"])[:50] or "—")] for r in res["results"]]
        table("Application Readiness (synthetic endpoint checks)",
              ["Application", "Status", "Score", "Latency", "Jitter", "Failed checks"], rows)
        for r in res["results"]:
            for a in r["advice"]:
                out(f"  [yellow]→[/yellow] {safe(r['name'])}: {safe(a)}")
        out(f"[dim]{safe(res['note'])}[/dim]")
    return EXIT_PROBLEM if any(r["status"] == "not_ready" for r in res["results"]) else EXIT_OK


# ── repairs ──────────────────────────────────────────────────────

def _repair_manager(st):
    from . import repairs, traffic

    def ctx():
        t = traffic.measure(0.2)
        return {"iface": t.get("primary"), "iface_type": t.get("primary_type")}
    return repairs.RepairManager(store=st, context_fn=ctx)


def cmd_repair(args) -> int:
    from . import repairs
    st = _store(must_exist=False) if config.load()["storage"]["enabled"] else None
    m = _repair_manager(st)
    try:
        if args.action == "list":
            items = m.catalog(args.for_kind)
            if args.json:
                emit_json({"repairs": items})
                return EXIT_OK
            rows = [[r["id"], safe(r["title"]), r["mode"], r["disruption"], "yes" if r["needs_admin"] else "no"]
                    for r in items]
            table("Repairs", ["ID", "What it does", "How", "Disruption", "Admin"], rows)
            out("[dim]Run one: internet-monitor repair run ID · guided repairs show steps and then measure.[/dim]")
            return EXIT_OK
        if args.action == "history":
            items = m.history(args.limit)
            if args.json:
                emit_json({"attempts": items})
                return EXIT_OK
            rows = [[r["attempt_id"][:8], _local(r["created_ts"]), r["repair_id"], r["status"],
                     r.get("outcome") or "—"] for r in items]
            table("Repair history", ["Attempt", "When", "Repair", "Status", "Outcome"], rows)
            return EXIT_OK
        if args.action == "verify":
            rec = m.verify(_attempt_id(m, args.id))
            return _report_attempt(rec, args)
        if args.action in ("prepare", "run"):
            p = m.prepare(args.id)
            if args.json and args.action == "prepare":
                emit_json({k: v for k, v in p.items() if k != "confirm_token"})
                return EXIT_OK
            out(f"[bold]{safe(p['title'])}[/bold]")
            out(f"  Impact: {safe(p['impact'])}")
            out(f"  Disruption: {p['disruption']} · undo: {safe(p.get('rollback') or 'not needed / not possible')}")
            plan = p["plan"]
            if plan["mode"] == "guided":
                out("\n  [yellow]This repair is done by you; the app will not change anything.[/yellow]")
                for i, step in enumerate(plan["steps"], 1):
                    out(f"   {i}. {safe(step)}")
                out(f"\n  Afterwards measure the effect: internet-monitor repair verify {p['attempt_id'][:8]}")
                return EXIT_OK
            if plan["command"]:
                out(f"  Command: [cyan]{safe(' '.join(plan['command']))}[/cyan]")
            if args.action == "prepare":
                out(f"\n  Prepared (attempt {p['attempt_id'][:8]}). Apply with: internet-monitor repair run {args.id}")
                return EXIT_OK
            if not args.yes:
                if not sys.stdin.isatty():
                    out("[red]Refusing to apply without confirmation: re-run with --yes.[/red]")
                    return EXIT_USAGE
                if input("\n  Apply this repair now? [y/N] ").strip().lower() not in ("y", "yes"):
                    out("  Cancelled. Nothing was changed.")
                    return EXIT_OK
            rec = m.execute(p["attempt_id"], p["confirm_token"], True)
            return _report_attempt(rec, args)
    except (repairs.RepairError, PermissionError, KeyError) as exc:
        out(f"[red]{safe(exc)}[/red]")
        return EXIT_USAGE
    finally:
        if st is not None:
            st.close()
    return EXIT_USAGE


def _attempt_id(m, prefix: str) -> str:
    for r in m.history(500):
        if r["attempt_id"].startswith(prefix):
            return r["attempt_id"]
    raise KeyError(f"no repair attempt matches {prefix}")


def _report_attempt(rec: dict, args) -> int:
    if args.json:
        emit_json(rec)
        return EXIT_OK if rec["status"] != "failed" else EXIT_PROBLEM
    if rec["status"] == "failed":
        res = rec.get("result") or {}
        out(f"[red]✗ The repair failed[/red]: {safe(res.get('error') or res.get('output') or 'unknown error')}")
        return EXIT_PROBLEM
    v = (rec.get("verification") or [{}])[-1]
    colour = {"improved": "green", "no_change": "yellow", "mixed": "yellow", "worse": "red"}.get(rec.get("outcome"),
                                                                                              "white")
    out(f"[{colour}]Outcome: {safe(rec.get('outcome') or 'applied')}[/]")
    for x in v.get("better") or []:
        out(f"  [green]+[/green] {safe(x)}")
    for x in v.get("worse") or []:
        out(f"  [red]−[/red] {safe(x)}")
    if v.get("note"):
        out(f"  [dim]{safe(v['note'])}[/dim]")
    return EXIT_OK


# ── background service ───────────────────────────────────────────

def cmd_service(args) -> int:
    from . import service
    try:
        if args.action == "install":
            res = service.install(args.port, args.method, dry_run=args.dry_run)
        elif args.action == "uninstall":
            res = service.uninstall(args.method)
        else:
            res = service.status(args.port)
    except ValueError as exc:
        out(f"[red]{safe(exc)}[/red]")
        return EXIT_UNAVAILABLE
    if args.json:
        emit_json(res)
        return EXIT_OK if res.get("ok", True) else EXIT_PROBLEM
    if args.action == "status":
        out(f"Installed: {'yes' if res['installed'] else 'no'} · responding on port {args.port}: "
            f"{'yes' if res['responding'] else 'no'}" + (f" · active: {res['active']}" if "active" in res else ""))
        out(f"[dim]Log: {safe(res['log'])}[/dim]")
        return EXIT_OK
    if args.action == "install" and args.dry_run:
        for path, content in res["files"].items():
            out(f"[bold]Would write {safe(path)}:[/bold]")
            print(content)  # plain: file content, not markup
        for argv in res["activate"]:
            out(f"[bold]Would run:[/bold] {safe(' '.join(argv))}")
        return EXIT_OK
    for step in res["steps"]:
        out("  " + safe(json.dumps(step)))
    if res.get("note"):
        out(f"[dim]{safe(res['note'])}[/dim]")
    if res.get("ok") is False:
        out("[red]✗ Not installed.[/red]")
        return EXIT_PROBLEM
    out("[green]✓ Done.[/green]")
    return EXIT_OK


# ── database ─────────────────────────────────────────────────────

def cmd_db(args) -> int:
    st = _store(must_exist=args.action != "status")
    if st is None:
        return EXIT_UNAVAILABLE
    try:
        if args.action == "status":
            res = st.status()
        elif args.action == "maintain":
            st.maintain()
            res = st.status()
        elif args.action == "backup":
            res = {"backup": str(st.backup(args.path))}
        elif args.action == "export":
            with open(args.path, "w", encoding="utf-8") as fh:
                res = {"rows": st.export_jsonl(fh), "file": args.path}
        else:
            from .storage import StorageError
            try:
                with open(args.path, encoding="utf-8") as fh:
                    res = {"imported": st.import_jsonl(fh)}
            except (OSError, StorageError) as exc:
                out(f"[red]Import refused: {safe(exc)}[/red]")
                return EXIT_USAGE
    finally:
        st.close()
    if args.json:
        emit_json(res)
    else:
        for k, v in res.items():
            out(f"  {k}: {safe(v)}")
    return EXIT_OK


# ── performance report ───────────────────────────────────────────

def cmd_report(args) -> int:
    from . import performance

    try:
        period_key, _ = performance.parse_period(args.period)
    except ValueError as exc:
        out(f"[red]{safe(exc)}[/red]")
        return EXIT_USAGE

    st = _store(must_exist=not args.run_speedtest)
    if st is None:
        return EXIT_UNAVAILABLE
    try:
        if args.run_speedtest:
            from . import speedtest as speedtest_mod

            if not args.json and not args.format:
                out(f"[cyan]Running real speed test against speed.cloudflare.com (up to ~{args.max_mb} MB)…[/cyan]")
            res = speedtest_mod.run(max_mb=args.max_mb)
            st.add_speedtest(time.time(), res, trigger="manual")
            st.flush()
        rep = performance.build_report(store=st, period=period_key)
    finally:
        st.close()

    if args.format or args.output:
        fmt = args.format or ("pdf" if (args.output or "").lower().endswith(".pdf") else "md")
        body, _, _ = performance.render_report(rep, fmt)
        if args.output:
            Path(args.output).write_bytes(body)
            out(f"[green]✓ Wrote performance report to {safe(args.output)}[/green]")
        elif fmt == "pdf":
            out("[red]PDF output requires -o/--output FILE.[/red]")
            return EXIT_USAGE
        else:
            sys.stdout.write(body.decode("utf-8"))
        return EXIT_OK

    if args.json:
        emit_json(rep)
        return EXIT_OK

    cov = rep["coverage"]
    rel = rep["reliability"]
    sm = rep["summary"]
    st_sm = sm["speedtest"]
    on = sm["ongoing"]
    par = sm["parameters"]

    def fv(v, suffix=""):
        return "—" if v is None else f"{v}{suffix}"

    out(f"[bold]Performance & Peak-Hour Report — {safe(cov['period_label'])}[/bold]")
    out(f"  Coverage: {cov['coverage_pct']}% ({cov['samples']} samples, {cov['gap_count']} gap(s)) · "
        f"Reliability: {rel['grade'] or '—'} ({fv(rel['score'], '/100')}) · "
        f"Uptime: {fv(rel['uptime_pct'], '%')} · Incidents: {rel['incidents_count']}\n")

    rows = [
        ["Real Download (Mbps)", fv((st_sm["download_mbps"] or {}).get("avg")),
         fv((st_sm["download_mbps"] or {}).get("median")), fv((st_sm["download_mbps"] or {}).get("min")),
         fv((st_sm["download_mbps"] or {}).get("max"))],
        ["Real Upload (Mbps)", fv((st_sm["upload_mbps"] or {}).get("avg")),
         fv((st_sm["upload_mbps"] or {}).get("median")), fv((st_sm["upload_mbps"] or {}).get("min")),
         fv((st_sm["upload_mbps"] or {}).get("max"))],
        ["Ongoing Download (Mbps)", fv(on["download_avg_mbps"]), fv(on["download_median_mbps"]), "—",
         fv(on["download_peak_mbps"])],
        ["Ongoing Upload (Mbps)", fv(on["upload_avg_mbps"]), fv(on["upload_median_mbps"]), "—",
         fv(on["upload_peak_mbps"])],
        ["Internet Latency (ms)", fv((par["internet_ms"] or {}).get("avg")),
         fv((par["internet_ms"] or {}).get("median")), "—", fv((par["internet_ms"] or {}).get("max"))],
        ["Router Latency (ms)", fv((par["gateway_ms"] or {}).get("avg")),
         fv((par["gateway_ms"] or {}).get("median")), "—", fv((par["gateway_ms"] or {}).get("max"))],
        ["DNS Lookup (ms)", fv((par["dns_ms"] or {}).get("avg")),
         fv((par["dns_ms"] or {}).get("median")), "—", fv((par["dns_ms"] or {}).get("max"))],
        ["Packet Loss (%)", fv((par["loss_pct"] or {}).get("avg")), "—", "—", fv((par["loss_pct"] or {}).get("max"))],
        ["Wi-Fi Signal (dBm)", fv((par["signal_dbm"] or {}).get("avg")), "—",
         fv((par["signal_dbm"] or {}).get("min")), "—"],
    ]
    table("Speed & Network Parameters", ["Metric", "Average", "Normal (median)", "Min", "Max / Peak"], rows)

    out("\n[bold]Peak Time vs. Normal Time[/bold]")
    for finding in rep["peak_analysis"]["findings"]:
        out(f"  • {safe(finding)}")

    if len(rep["daily_summary"]) > 1:
        drows = [
            [
                d["date"],
                fv(d["speedtest_down_avg_mbps"]),
                fv(d["speedtest_up_avg_mbps"]),
                f"{fv(d['ongoing_down_avg_mbps'])} / {fv(d['ongoing_down_peak_mbps'])}",
                fv(d["internet_ms_avg"]),
                fv(d["loss_pct_avg"]),
                fv(d["uptime_pct"], "%"),
                str(d["speedtest_count"]),
            ]
            for d in rep["daily_summary"]
        ]
        out("")
        table("Daily Breakdown",
              ["Date", "Real ↓ Mbps", "Real ↑ Mbps", "Ongoing ↓ avg/peak", "Latency ms", "Loss %", "Uptime", "Tests"],
              drows)
    return EXIT_OK


# ── doctor ───────────────────────────────────────────────────────

def cmd_doctor(args) -> int:
    import platform

    from . import __version__, service
    from .server import STATIC_ROOT
    checks = []

    def add(name, ok, detail, fix=None):
        checks.append({"check": name, "ok": ok, "detail": detail, "fix": fix})

    add("Python", sys.version_info >= (3, 9), platform.python_version(), "Python 3.9 or newer is required")
    try:
        import psutil  # noqa: F401
        add("psutil", True, "installed")
    except ImportError:
        add("psutil", False, "missing: traffic and per-app features unavailable", 'pip install "psutil>=5.9"')
    add("Dashboard files", (STATIC_ROOT / "index.html").is_file() and (STATIC_ROOT / "vendor" / "chart.umd.js").is_file(),
        str(STATIC_ROOT), "reinstall with pip install .")
    from .storage import default_path
    db_path = Path(config.load()["storage"]["path"] or default_path())
    if not db_path.exists():  # doctor only looks; it never creates files
        add("Database", True, f"not created yet ({db_path}); serve creates it")
    else:
        try:
            st = _store()
            s = st.status()
            st.close()
            add("Database", s["last_error"] is None, f"{s['path']} ({round(s['size_bytes'] / 1e6, 1)} MB, "
                f"schema v{s['schema_version']})" + (f"; {s['recovered']}" if s["recovered"] else ""))
        except Exception as exc:
            add("Database", False, str(exc), "check folder permissions or set storage.path in config.json")
    from .providers import get_provider
    caps = get_provider().capabilities()
    supported = [k for k, v in caps.items() if isinstance(v, dict) and v.get("supported") in (True, "partial")]
    add("Wi-Fi provider", True, f"{platform.system()}: " + (", ".join(supported) or "no Wi-Fi measurements"))
    try:
        sv = service.status()
        add("Background service", True, f"installed: {sv['installed']}, responding: {sv['responding']}",
            None if sv["installed"] else "optional: internet-monitor service install")
    except ValueError as exc:
        add("Background service", True, str(exc))
    from .readiness import load_profiles
    bad = [p for p in load_profiles().values() if p.get("invalid")]
    add("Application profiles", not bad, f"{len(bad)} invalid" if bad else "all valid",
        "; ".join(f"{p['id']}: {p['errors'][0]}" for p in bad)[:200] or None)
    if args.json:
        emit_json({"version": __version__, "checks": checks})
    else:
        for c in checks:
            out(f"  {'[green]✓[/green]' if c['ok'] else '[red]✗[/red]'} {c['check']}: {safe(c['detail'])}")
            if not c["ok"] and c["fix"]:
                out(f"      [yellow]→ {safe(c['fix'])}[/yellow]")
    return EXIT_OK if all(c["ok"] for c in checks) else EXIT_PROBLEM


# ── registration ─────────────────────────────────────────────────

def register(sub, common) -> None:
    from .incidents import KINDS

    inc = sub.add_parser("incidents", parents=[common], help="Network Black Box: recorded incidents")
    inc.add_argument("action", choices=["list", "show", "export", "replay", "validate", "import"])
    inc.add_argument("id", nargs="?", help="incident ID (a unique prefix is enough), or FILE for validate/import")
    inc.add_argument("--window", default="30d", help="list: period, e.g. 1d, 7d (default 30d)")
    inc.add_argument("--kind", choices=sorted(KINDS), help="list: only this kind")
    inc.add_argument("--limit", type=int, default=50)
    inc.add_argument("--format", choices=["json", "md", "html", "csv", "pdf"], default="md", help="export format")
    inc.add_argument("-o", "--output", help="export: write to FILE instead of the console")
    inc.add_argument("--no-redact", action="store_true", help="export: keep network names and addresses")
    inc.set_defaults(func=_incidents_entry)

    rd = sub.add_parser("readiness", parents=[common], help="Application Readiness: can Teams, GitHub, PyPI… be reached?")
    rd.add_argument("--profile", action="append", help="profile id (repeatable); default: all")
    rd.add_argument("--list", action="store_true", help="list available profiles")
    rd.set_defaults(func=cmd_readiness)

    rp = sub.add_parser("repair", parents=[common], help="Verified Repairs: safe fixes, applied with consent, then measured")
    rp.add_argument("action", choices=["list", "prepare", "run", "verify", "history"])
    rp.add_argument("id", nargs="?", help="repair id (prepare/run) or attempt id prefix (verify)")
    rp.add_argument("--for", dest="for_kind", choices=sorted(KINDS), help="list: repairs for this incident kind")
    rp.add_argument("--yes", action="store_true", help="run: apply without asking (still never runs guided repairs)")
    rp.add_argument("--limit", type=int, default=30)
    rp.set_defaults(func=_repair_entry)

    sv = sub.add_parser("service", parents=[common], help="run in the background at login (no admin rights)")
    sv.add_argument("action", choices=["install", "uninstall", "status"])
    sv.add_argument("--port", type=int, default=8765)
    sv.add_argument("--method", choices=["startup", "task"], default="startup", help="Windows only")
    sv.add_argument("--dry-run", action="store_true", help="install: show what would be written, change nothing")
    sv.set_defaults(func=cmd_service)

    db = sub.add_parser("db", parents=[common], help="local database: status, backup, export, import, maintain")
    db.add_argument("action", choices=["status", "backup", "export", "import", "maintain"])
    db.add_argument("path", nargs="?", help="file for backup/export/import")
    db.set_defaults(func=_db_entry)

    sub.add_parser("doctor", parents=[common], help="check the installation and suggest fixes") \
        .set_defaults(func=cmd_doctor)

    rp_perf = sub.add_parser("report", parents=[common],
                             help="Performance Reports & Peak-Hour Analysis (24h, 1d, 2d, 3d, 7d, 30d, 90d)")
    rp_perf.add_argument("--period", default="24h",
                         help="report period: 24h, 1d, 2d, 3d, 7d, week, 14d, 30d, 90d (default 24h)")
    rp_perf.add_argument("--format", choices=["json", "md", "html", "csv", "pdf"], default=None,
                         help="export report format")
    rp_perf.add_argument("-o", "--output", help="write exported report to FILE")
    rp_perf.add_argument("--run-speedtest", action="store_true",
                         help="run a real Cloudflare speed test now before generating the report")
    rp_perf.add_argument("--max-mb", type=int, default=25, help="data cap for --run-speedtest (default 25 MB)")
    rp_perf.set_defaults(func=cmd_report)


def _incidents_entry(args) -> int:
    needs_id = args.action in ("show", "export", "replay", "validate", "import")
    if needs_id and not args.id:
        out(f"[red]incidents {args.action} needs an {'ID' if args.action in ('show', 'export', 'replay') else 'FILE'}"
            "[/red]")
        return EXIT_USAGE
    if args.action in ("validate", "import"):
        args.file = args.id
    return cmd_incidents(args)


def _repair_entry(args) -> int:
    if args.action in ("prepare", "run", "verify") and not args.id:
        out(f"[red]repair {args.action} needs an ID (see: internet-monitor repair list)[/red]")
        return EXIT_USAGE
    return cmd_repair(args)


def _db_entry(args) -> int:
    if args.action in ("backup", "export", "import") and not args.path:
        out(f"[red]db {args.action} needs a file path[/red]")
        return EXIT_USAGE
    return cmd_db(args)

