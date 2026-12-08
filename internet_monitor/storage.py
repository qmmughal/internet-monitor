"""Persistent local storage (SQLite) for history, incidents, readiness and repairs.

* WAL journal mode, so the dashboard can read while the collector writes.
* Numbered migrations recorded in ``schema_migrations``.
* One writer thread commits queued writes in batches (every ~2 s or 200 rows).
  Reads use short-lived connections per call, so any thread may read.
* Retention tiers: raw samples 7 days, minute aggregates 30 days, hourly
  180 days, daily 365 days (all configurable), plus a size cap.
* ``backup()`` uses SQLite's online backup; ``export_jsonl``/``import_jsonl``
  move data between installations.
* On open the file is checked; a corrupt file is moved aside and a new one is
  created, and the reason is reported by ``status()``.

Nothing here is ever sent anywhere. The file lives in the configuration folder.
"""

from __future__ import annotations

import json
import os
import queue
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from . import config

DB_NAME = "internet-monitor.db"

# Columns of the samples table as migration 1 created it. Never change this tuple: add a migration.
_SAMPLE_COLUMNS_V1 = ("ts", "mode", "connected", "ssid", "bssid", "signal_dbm", "signal_mode", "channel", "band",
                      "gateway_ms", "gateway_loss_pct", "internet_ms", "dns_ms", "error", "iface", "iface_type",
                      "rx_bps", "tx_bps", "probed", "link_mbps")
SAMPLE_COLUMNS = _SAMPLE_COLUMNS_V1 + ("captive",)
_BOOL_COLUMNS = ("connected", "probed", "captive")

TIERS = {"minute": 60, "hour": 3600, "day": 86400}

# Aggregated columns: (output name, SQL expression over raw samples)
_AGG = (
    ("n", "COUNT(*)"),
    ("connected_n", "SUM(connected)"),
    ("signal_avg", "AVG(signal_dbm)"), ("signal_min", "MIN(signal_dbm)"),
    ("gateway_avg", "AVG(gateway_ms)"), ("gateway_max", "MAX(gateway_ms)"),
    ("loss_avg", "AVG(gateway_loss_pct)"),
    ("internet_avg", "AVG(internet_ms)"), ("internet_max", "MAX(internet_ms)"),
    ("internet_n", "COUNT(internet_ms)"),
    ("dns_avg", "AVG(dns_ms)"), ("dns_max", "MAX(dns_ms)"),
    ("rx_avg", "AVG(rx_bps)"), ("rx_max", "MAX(rx_bps)"),
    ("tx_avg", "AVG(tx_bps)"), ("tx_max", "MAX(tx_bps)"),
)

MIGRATIONS: List[Tuple[int, str]] = [
    (1, f"""
    CREATE TABLE samples ({", ".join(c + (" REAL NOT NULL" if c == "ts" else "") for c in _SAMPLE_COLUMNS_V1)});
    CREATE INDEX samples_ts ON samples(ts);
    CREATE TABLE aggregates (tier TEXT NOT NULL, bucket REAL NOT NULL,
        {", ".join(name + " REAL" for name, _ in _AGG)}, PRIMARY KEY (tier, bucket));
    CREATE TABLE events (ts REAL NOT NULL, type TEXT NOT NULL, detail TEXT, data TEXT);
    CREATE INDEX events_ts ON events(ts);
    CREATE TABLE alerts (id INTEGER PRIMARY KEY, ts REAL NOT NULL, type TEXT, severity TEXT, title TEXT,
        detail TEXT, evidence TEXT, simulated INTEGER, acknowledged INTEGER DEFAULT 0);
    CREATE INDEX alerts_ts ON alerts(ts);
    CREATE TABLE coverage (start REAL NOT NULL, end REAL NOT NULL, kind TEXT NOT NULL, reason TEXT);
    CREATE INDEX coverage_start ON coverage(start);
    CREATE TABLE incidents (id TEXT PRIMARY KEY, started REAL NOT NULL, ended REAL, state TEXT NOT NULL,
        kind TEXT NOT NULL, severity TEXT, data TEXT NOT NULL, updated REAL NOT NULL);
    CREATE INDEX incidents_started ON incidents(started);
    CREATE TABLE readiness (ts REAL NOT NULL, profile TEXT NOT NULL, status TEXT, score REAL, data TEXT);
    CREATE INDEX readiness_ts ON readiness(ts);
    CREATE TABLE repairs (id TEXT PRIMARY KEY, ts REAL NOT NULL, repair_id TEXT NOT NULL, status TEXT,
        data TEXT NOT NULL);
    CREATE TABLE security_runs (ts REAL NOT NULL, data TEXT NOT NULL);
    CREATE TABLE device_scans (ts REAL NOT NULL, data TEXT NOT NULL);
    CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT);
    """),
    (2, "ALTER TABLE samples ADD COLUMN captive INTEGER;"),
    (3, """
    CREATE TABLE speedtests (
        ts REAL NOT NULL,
        mode TEXT NOT NULL,
        download_mbps REAL,
        upload_mbps REAL,
        latency_ms REAL,
        jitter_ms REAL,
        loss_pct REAL,
        data_used_mb REAL,
        server TEXT,
        trigger TEXT NOT NULL DEFAULT 'manual',
        data TEXT NOT NULL
    );
    CREATE INDEX speedtests_ts ON speedtests(ts);
    """),
]

DEFAULT_RETENTION_DAYS = {"raw": 7, "minute": 30, "hour": 180, "day": 365, "records": 365}

# Tables that hold dated records, with their time column, for retention and export
RECORD_TABLES = {"events": "ts", "alerts": "ts", "coverage": "start", "incidents": "started",
                 "readiness": "ts", "repairs": "ts", "security_runs": "ts", "device_scans": "ts",
                 "speedtests": "ts"}
EXPORT_TABLES = ("samples", "aggregates") + tuple(RECORD_TABLES) + ("kv",)


class StorageError(RuntimeError):
    pass


def default_path() -> Path:
    return config.home() / DB_NAME


class Store:
    """Thread-safe SQLite store. Create one per process and call ``close()`` on exit."""

    def __init__(self, path: Optional[os.PathLike] = None, retention_days: Optional[Dict[str, float]] = None,
                 max_mb: float = 500.0, batch_s: float = 2.0, clock: Callable[[], float] = time.time) -> None:
        self.path = Path(path) if path else default_path()
        self.retention = dict(DEFAULT_RETENTION_DAYS, **(retention_days or {}))
        self.max_bytes = int(max_mb * 1024 * 1024) if max_mb else 0
        self.batch_s = batch_s
        self.clock = clock
        self.recovered: Optional[str] = None
        self.last_error: Optional[str] = None
        self.last_maintenance: Optional[float] = None
        self._q: "queue.Queue[Optional[Tuple[str, Any]]]" = queue.Queue(maxsize=50_000)
        self._dropped = 0
        self._closed = False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._open_checked()
        self._writer = threading.Thread(target=self._write_loop, name="internet-monitor-db", daemon=True)
        self._writer.start()

    # ── connection management ──────────────────────────────────
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=10, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def _open_checked(self) -> None:
        try:
            self._init_db()
        except sqlite3.DatabaseError as exc:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            aside = self.path.with_name(f"{self.path.name}.corrupt-{stamp}")
            for suffix in ("", "-wal", "-shm"):
                p = Path(str(self.path) + suffix)
                if p.exists():
                    os.replace(p, str(aside) + suffix)
            self.recovered = f"database could not be opened ({exc}); moved to {aside.name} and started a new one"
            self._init_db()

    def _init_db(self) -> None:
        with closing(self._connect()) as conn:
            new = not self.path.exists() or self.path.stat().st_size == 0
            if new:
                conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
            mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            if str(mode).lower() != "wal":
                self.last_error = f"WAL mode unavailable (journal_mode={mode})"
            conn.execute("PRAGMA synchronous=NORMAL")
            check = conn.execute("PRAGMA quick_check").fetchone()[0]
            if check != "ok":
                raise sqlite3.DatabaseError(f"integrity check failed: {check}")
            conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied REAL)")
            done = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
            for version, sql in MIGRATIONS:
                if version in done:
                    continue
                conn.executescript("BEGIN;" + sql + f"; INSERT INTO schema_migrations VALUES ({version}, {time.time()}); COMMIT;")

    @property
    def schema_version(self) -> int:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
            return int(row[0] or 0)

    # ── writes (queued) ────────────────────────────────────────
    def _put(self, sql: str, params: Any = ()) -> None:
        if self._closed:
            raise StorageError("store is closed")
        try:
            self._q.put_nowait((sql, params))
        except queue.Full:  # bounded memory: drop and count rather than block the collector
            self._dropped += 1

    def _write_loop(self) -> None:
        conn = self._connect()
        try:
            while True:
                item = self._q.get()
                if item is None:
                    self._q.task_done()
                    break
                batch = [item]
                deadline = time.monotonic() + self.batch_s
                stop = False
                while len(batch) < 200:
                    try:
                        nxt = self._q.get(timeout=max(0.0, deadline - time.monotonic()))
                    except queue.Empty:
                        break
                    if nxt is None:
                        stop = True
                        self._q.task_done()
                        break
                    batch.append(nxt)
                self._commit(conn, batch)
                for _ in batch:
                    self._q.task_done()
                if stop:
                    break
        finally:
            conn.close()

    def _commit(self, conn: sqlite3.Connection, batch: list) -> None:
        try:
            with conn:
                for sql, params in batch:
                    if callable(sql):
                        sql(conn)
                    else:
                        conn.execute(sql, params)
        except sqlite3.Error as exc:  # retry row by row so one bad row does not lose the batch
            self.last_error = f"write failed: {exc}"
            for sql, params in batch:
                try:
                    with conn:
                        sql(conn) if callable(sql) else conn.execute(sql, params)
                except sqlite3.Error as exc2:
                    self.last_error = f"write failed: {exc2}"

    def flush(self, timeout: float = 10.0) -> None:
        """Block until every queued write is committed."""
        end = time.monotonic() + timeout
        while self._q.unfinished_tasks and time.monotonic() < end:
            time.sleep(0.01)

    def run(self, fn: Callable[[sqlite3.Connection], None]) -> None:
        """Queue a function that writes with the writer's connection (inside its transaction)."""
        self._put(fn)  # type: ignore[arg-type]

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._q.put(None)
        self._writer.join(timeout=15)
        try:
            with closing(self._connect()) as conn:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass

    # ── reads ──────────────────────────────────────────────────
    def query(self, sql: str, params: Iterable = ()) -> List[sqlite3.Row]:
        with closing(self._connect()) as conn:
            return conn.execute(sql, tuple(params)).fetchall()

    # ── typed helpers ──────────────────────────────────────────
    def add_sample(self, d: dict) -> None:
        cols = ", ".join(SAMPLE_COLUMNS)
        marks = ", ".join("?" for _ in SAMPLE_COLUMNS)
        vals = [int(d[c]) if c in _BOOL_COLUMNS and d.get(c) is not None else d.get(c)
                for c in SAMPLE_COLUMNS]
        self._put(f"INSERT INTO samples ({cols}) VALUES ({marks})", vals)

    def samples(self, since: float, until: Optional[float] = None, limit: int = 100_000) -> List[dict]:
        rows = self.query("SELECT * FROM samples WHERE ts >= ? AND ts <= ? ORDER BY ts LIMIT ?",
                          (since, until if until is not None else 1e18, limit))
        out = []
        for r in rows:
            d = dict(r)
            d["connected"] = bool(d["connected"])
            for c in ("probed", "captive"):
                d[c] = None if d.get(c) is None else bool(d[c])
            out.append(d)
        return out

    def clear_history(self) -> None:
        """Delete measurements, events and gaps (incidents, repairs and readiness are kept)."""
        for table in ("samples", "aggregates", "events", "coverage"):
            self._put(f"DELETE FROM {table}")
        self._put("DELETE FROM kv WHERE key LIKE 'rollup:%'")

    def add_event(self, ts: float, type_: str, detail: str, data: dict) -> None:
        self._put("INSERT INTO events VALUES (?, ?, ?, ?)", (ts, type_, detail, json.dumps(data)))

    def events(self, since: float, until: Optional[float] = None) -> List[dict]:
        rows = self.query("SELECT * FROM events WHERE ts >= ? AND ts <= ? ORDER BY ts",
                          (since, until if until is not None else 1e18))
        return [dict(r, data=json.loads(r["data"] or "{}")) for r in rows]

    def add_alert(self, a: dict) -> None:
        self._put("INSERT OR REPLACE INTO alerts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                  (a["id"], a["ts"], a["type"], a["severity"], a["title"], a["detail"], json.dumps(a["evidence"]),
                   int(bool(a.get("simulated"))), int(bool(a.get("acknowledged")))))

    def ack_alert(self, alert_id: int) -> None:
        self._put("UPDATE alerts SET acknowledged = 1 WHERE id = ?", (alert_id,))

    def clear_alerts(self) -> None:
        self._put("DELETE FROM alerts")

    def alerts(self, limit: int = 500) -> List[dict]:
        rows = self.query("SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (limit,))
        out = [dict(r, evidence=json.loads(r["evidence"] or "[]"), simulated=bool(r["simulated"]),
                    acknowledged=bool(r["acknowledged"])) for r in rows]
        return list(reversed(out))

    def add_gap(self, start: float, end: float, reason: str, kind: str = "gap") -> None:
        self._put("INSERT INTO coverage VALUES (?, ?, ?, ?)", (start, end, kind, reason))

    def gaps(self, since: float, until: Optional[float] = None) -> List[dict]:
        rows = self.query("SELECT * FROM coverage WHERE end >= ? AND start <= ? ORDER BY start",
                          (since, until if until is not None else 1e18))
        return [dict(r) for r in rows]

    def put_incident(self, inc: dict) -> None:
        self._put("INSERT OR REPLACE INTO incidents VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                  (inc["incident_id"], inc["started_ts"], inc.get("ended_ts"), inc["state"], inc["classification"],
                   inc.get("severity"), json.dumps(inc), self.clock()))

    def incidents(self, since: float = 0, limit: int = 200, kind: Optional[str] = None) -> List[dict]:
        sql = "SELECT data FROM incidents WHERE started >= ?"
        params: list = [since]
        if kind:
            sql += " AND kind = ?"
            params.append(kind)
        sql += " ORDER BY started DESC LIMIT ?"
        params.append(limit)
        return [json.loads(r["data"]) for r in self.query(sql, params)]

    def incident(self, incident_id: str) -> Optional[dict]:
        rows = self.query("SELECT data FROM incidents WHERE id = ?", (incident_id,))
        return json.loads(rows[0]["data"]) if rows else None

    def add_readiness(self, ts: float, profile: str, status: str, score: Optional[float], data: dict) -> None:
        self._put("INSERT INTO readiness VALUES (?, ?, ?, ?, ?)", (ts, profile, status, score, json.dumps(data)))

    def readiness_history(self, profile: Optional[str], since: float, limit: int = 500) -> List[dict]:
        if profile:
            rows = self.query("SELECT ts, profile, status, score FROM readiness WHERE profile = ? AND ts >= ? "
                              "ORDER BY ts DESC LIMIT ?", (profile, since, limit))
        else:
            rows = self.query("SELECT ts, profile, status, score FROM readiness WHERE ts >= ? ORDER BY ts DESC "
                              "LIMIT ?", (since, limit))
        return [dict(r) for r in reversed(rows)]

    def put_repair(self, rec: dict) -> None:
        self._put("INSERT OR REPLACE INTO repairs VALUES (?, ?, ?, ?, ?)",
                  (rec["attempt_id"], rec["created_ts"], rec["repair_id"], rec["status"], json.dumps(rec)))

    def repairs(self, limit: int = 100) -> List[dict]:
        return [json.loads(r["data"]) for r in self.query("SELECT data FROM repairs ORDER BY ts DESC LIMIT ?",
                                                          (limit,))]

    def add_security_run(self, ts: float, data: dict) -> None:
        self._put("INSERT INTO security_runs VALUES (?, ?)", (ts, json.dumps(data, default=str)))

    def add_device_scan(self, ts: float, data: dict) -> None:
        self._put("INSERT INTO device_scans VALUES (?, ?)", (ts, json.dumps(data, default=str)))

    def add_speedtest(self, ts: float, result: dict, trigger: str = "manual") -> None:
        lat = result.get("latency") or {}
        self._put(
            "INSERT INTO speedtests VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                ts,
                result.get("mode") or "unavailable",
                result.get("download_mbps"),
                result.get("upload_mbps"),
                lat.get("median_ms"),
                lat.get("jitter_ms"),
                lat.get("loss_pct"),
                result.get("data_used_mb"),
                result.get("server"),
                trigger,
                json.dumps(result, default=str),
            ),
        )

    def speedtests(self, since: float, until: Optional[float] = None, limit: int = 2000) -> List[dict]:
        rows = self.query(
            "SELECT ts, mode, download_mbps, upload_mbps, latency_ms, jitter_ms, loss_pct, "
            "data_used_mb, server, trigger, data FROM speedtests "
            "WHERE ts >= ? AND ts <= ? ORDER BY ts ASC LIMIT ?",
            (since, until if until is not None else 1e18, limit),
        )
        out = []
        for r in rows:
            raw = {}
            try:
                raw = json.loads(r["data"] or "{}")
            except ValueError:
                raw = {}
            out.append({
                "ts": r["ts"],
                "timestamp": datetime.fromtimestamp(r["ts"], timezone.utc).isoformat(timespec="seconds"),
                "mode": r["mode"],
                "download_mbps": r["download_mbps"],
                "upload_mbps": r["upload_mbps"],
                "latency_ms": r["latency_ms"],
                "jitter_ms": r["jitter_ms"],
                "loss_pct": r["loss_pct"],
                "data_used_mb": r["data_used_mb"],
                "server": r["server"],
                "trigger": r["trigger"],
                "errors": raw.get("errors") or [],
                "started": raw.get("started"),
                "finished": raw.get("finished"),
            })
        return out

    def get_kv(self, key: str, default: Any = None) -> Any:
        rows = self.query("SELECT value FROM kv WHERE key = ?", (key,))
        return json.loads(rows[0]["value"]) if rows else default

    def set_kv(self, key: str, value: Any) -> None:
        self._put("INSERT OR REPLACE INTO kv VALUES (?, ?)", (key, json.dumps(value)))

    # ── aggregates ─────────────────────────────────────────────
    def aggregates(self, tier: str, since: float, until: Optional[float] = None) -> List[dict]:
        if tier not in TIERS:
            raise ValueError(f"tier must be one of {', '.join(TIERS)}")
        rows = self.query("SELECT * FROM aggregates WHERE tier = ? AND bucket >= ? AND bucket <= ? ORDER BY bucket",
                          (tier, since, until if until is not None else 1e18))
        return [dict(r) for r in rows]

    def rollup(self, now: Optional[float] = None) -> None:
        """(Re)compute aggregates for every bucket that may have changed since the last roll-up."""
        now = now if now is not None else self.clock()

        def work(conn: sqlite3.Connection) -> None:
            for tier, size in TIERS.items():
                key = f"rollup:{tier}"
                row = conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
                start = json.loads(row[0]) if row else 0.0
                start = (start // size) * size
                exprs = ", ".join(expr for _, expr in _AGG)
                names = ", ".join(name for name, _ in _AGG)
                conn.execute(f"INSERT OR REPLACE INTO aggregates (tier, bucket, {names}) "
                             f"SELECT ?, CAST(ts / ? AS INTEGER) * ?, {exprs} FROM samples WHERE ts >= ? "
                             f"GROUP BY CAST(ts / ? AS INTEGER)", (tier, size, size, start, size))
                conn.execute("INSERT OR REPLACE INTO kv VALUES (?, ?)", (key, json.dumps((now // size) * size)))
        self.run(work)

    # ── maintenance ────────────────────────────────────────────
    def maintain(self, now: Optional[float] = None) -> None:
        """Roll up, apply retention, enforce the size cap. Safe to call often (the collector does every 10 min)."""
        now = now if now is not None else self.clock()
        self.rollup(now)
        day = 86400.0
        r = self.retention

        def retention(conn: sqlite3.Connection) -> None:
            conn.execute("DELETE FROM samples WHERE ts < ?", (now - r["raw"] * day,))
            for tier in TIERS:
                conn.execute("DELETE FROM aggregates WHERE tier = ? AND bucket < ?", (tier, now - r[tier] * day))
            for table, col in RECORD_TABLES.items():
                conn.execute(f"DELETE FROM {table} WHERE {col} < ?", (now - r["records"] * day,))
        self.run(retention)
        self.flush()
        self._enforce_size()
        self.last_maintenance = now

    def size_bytes(self) -> int:
        total = 0
        for suffix in ("", "-wal"):
            p = Path(str(self.path) + suffix)
            if p.exists():
                total += p.stat().st_size
        return total

    def _enforce_size(self) -> None:
        if not self.max_bytes or self.size_bytes() <= self.max_bytes:
            return

        def trim(conn: sqlite3.Connection) -> None:
            # Oldest raw samples go first, then minute aggregates; incidents and repairs are kept.
            for table, col, where in (("samples", "ts", ""), ("aggregates", "bucket", "AND tier = 'minute'")):
                row = conn.execute(f"SELECT MIN({col}), MAX({col}) FROM {table} WHERE 1=1 {where}").fetchone()
                if row[0] is None:
                    continue
                cut = row[0] + (row[1] - row[0]) * 0.25
                conn.execute(f"DELETE FROM {table} WHERE {col} < ? {where}", (cut,))
        for _ in range(8):
            self.run(trim)
            self.flush()
            with closing(self._connect()) as conn:
                conn.execute("PRAGMA incremental_vacuum").fetchall()  # runs one page per fetched row
                conn.commit()
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
            if self.size_bytes() <= self.max_bytes:
                break

    # ── backup / export / import ───────────────────────────────
    def backup(self, dest: os.PathLike) -> Path:
        self.flush()
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as src, closing(sqlite3.connect(str(dest))) as out:
            src.backup(out)
        return dest

    def export_jsonl(self, fh, since: float = 0) -> int:
        """Write one JSON object per line: {"table": ..., "row": {...}}. Returns rows written."""
        self.flush()
        n = 0
        fh.write(json.dumps({"format": "internet-monitor-export", "schema_version": self.schema_version}) + "\n")
        for table in EXPORT_TABLES:
            col = "ts" if table == "samples" else "bucket" if table == "aggregates" else RECORD_TABLES.get(table)
            sql = f"SELECT * FROM {table}" + (f" WHERE {col} >= ?" if col else "")
            for r in self.query(sql, (since,) if col else ()):
                fh.write(json.dumps({"table": table, "row": dict(r)}) + "\n")
                n += 1
        return n

    def import_jsonl(self, fh) -> Dict[str, int]:
        """Import rows from ``export_jsonl``. Unknown tables and columns are refused, not guessed."""
        try:
            header = json.loads(fh.readline() or "{}")
        except ValueError:
            header = {}
        if not isinstance(header, dict) or header.get("format") != "internet-monitor-export":
            raise StorageError("not an Internet Monitor export file")
        counts: Dict[str, int] = {}
        known = {t: {r[1] for r in self.query(f"PRAGMA table_info({t})")} for t in EXPORT_TABLES}
        rows: List[Tuple[str, dict]] = []
        for line_no, line in enumerate(fh, start=2):
            if not line.strip():
                continue
            try:
                item = json.loads(line)
                table, row = item["table"], item["row"]
            except (ValueError, KeyError, TypeError):
                raise StorageError(f"line {line_no}: not an export record") from None
            if table not in known or not isinstance(row, dict) or not set(row) <= known[table]:
                raise StorageError(f"line {line_no}: unknown table or column")
            rows.append((table, row))

        def write(conn: sqlite3.Connection) -> None:
            for table, row in rows:
                cols = list(row)
                verb = "INSERT OR REPLACE" if table in ("incidents", "repairs", "kv", "aggregates") else "INSERT"
                conn.execute(f"{verb} INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                             [row[c] for c in cols])
                counts[table] = counts.get(table, 0) + 1
            conn.execute("DELETE FROM kv WHERE key LIKE 'rollup:%'")  # re-aggregate imported samples
        self.run(write)
        self.flush()
        return counts

    def status(self) -> dict:
        counts = {}
        for t in ("samples", "incidents", "readiness", "repairs", "coverage", "speedtests"):
            try:
                counts[t] = self.query(f"SELECT COUNT(*) FROM {t}")[0][0]
            except sqlite3.Error:
                counts[t] = None
        oldest = self.query("SELECT MIN(ts) FROM samples")[0][0]
        return {"path": str(self.path), "size_bytes": self.size_bytes(), "max_bytes": self.max_bytes,
                "schema_version": self.schema_version, "retention_days": self.retention, "rows": counts,
                "oldest_sample_ts": oldest, "pending_writes": self._q.qsize(), "dropped_writes": self._dropped,
                "recovered": self.recovered, "last_error": self.last_error,
                "last_maintenance_ts": self.last_maintenance}
