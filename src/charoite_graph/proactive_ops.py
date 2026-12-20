"""Local operational SQLite store for Wave 5 shadow triggers, attention gate, and feedback.

Stored strictly outside the Obsidian vault (in `data/`, never synced to iCloud/Obsidian).
Losing this database never damages Markdown knowledge: it holds ONLY opaque operational
identifiers (`graph_id`, `trigger_kind`, `item_key`), timestamps, gate outcomes, and
owner usefulness signals — never meeting transcripts, fact texts, questions, or profile text.

Every read/write query is isolated by `graph_id`, and attention-gate admission + logging
runs inside a single `BEGIN IMMEDIATE` transaction so concurrent CLI / morning-brief runs
cannot double-admit a candidate or bypass daily budgets.

Модуль — член пакета `charoite_graph`: импортирует только stdlib и членов пакета.
"""
from __future__ import annotations

from contextlib import contextmanager
import dataclasses
import datetime as dt
import math
import os
import pathlib
import re
import sqlite3
import stat

from charoite_graph.text_norm import fold

SCHEMA_VERSION = 1
_OPS_KIND = "charoite_proactive_ops_v1"

VALID_TRIGGERS: frozenset[str] = frozenset({
    "morning_console",
    "pre_meeting_brief",
    "post_stop_debrief",
    "curiosity_question",
})
VALID_OUTCOMES: frozenset[str] = frozenset({
    "would_deliver",
    "suppressed",
    "delivered",
})
VALID_SIGNALS: frozenset[str] = frozenset({
    "useful",
    "noise",
    "snooze",
})

_GRAPH_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_ITEM_KEY_RE = re.compile(r"^[A-Za-z0-9_.:-]{4,64}$")
_SYSTEM_SYMLINK_PREFIXES: frozenset[str] = frozenset({"/var", "/tmp", "/etc"})
_SQLITE_SIDECAR_SUFFIXES: tuple[str, ...] = ("-wal", "-shm", "-journal")

_DDL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS shadow_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    graph_id TEXT NOT NULL,
    trigger_kind TEXT NOT NULL,
    item_key TEXT NOT NULL,
    outcome TEXT NOT NULL,
    reason TEXT NOT NULL,
    salience REAL NOT NULL,
    shadow_only INTEGER NOT NULL,
    acted_at_utc TEXT NOT NULL,
    day_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_shadow_graph_trigger_item
    ON shadow_events(graph_id, trigger_kind, item_key, outcome, acted_at_utc);
CREATE INDEX IF NOT EXISTS idx_shadow_graph_day
    ON shadow_events(graph_id, trigger_kind, day_utc, outcome);
CREATE INDEX IF NOT EXISTS idx_shadow_graph_time
    ON shadow_events(graph_id, acted_at_utc);

CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    graph_id TEXT NOT NULL,
    item_key TEXT NOT NULL,
    signal TEXT NOT NULL,
    acted_at_utc TEXT NOT NULL,
    snooze_until_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_feedback_graph_item
    ON feedback(graph_id, item_key, acted_at_utc, id);
CREATE INDEX IF NOT EXISTS idx_feedback_graph_time
    ON feedback(graph_id, acted_at_utc);
"""


@dataclasses.dataclass(frozen=True)
class GateDecision:
    """Outcome of atomic attention-gate evaluation for one candidate item."""
    outcome: str      # would_deliver | delivered | suppressed
    reason: str
    item_key: str
    salience: float
    shadow_only: bool


def _require_graph_id(graph_id: str) -> str:
    gid = (graph_id or "").strip()
    if not _GRAPH_ID_RE.match(gid):
        raise ValueError("invalid graph_id")
    return gid


def _require_item_key(item_key: str) -> str:
    key = (item_key or "").strip()
    if not _ITEM_KEY_RE.match(key):
        raise ValueError("invalid item_key")
    return key


def _require_trigger(trigger_kind: str) -> str:
    tk = fold((trigger_kind or "").strip())
    if tk not in VALID_TRIGGERS:
        raise ValueError(f"unsupported trigger_kind: {trigger_kind!r}")
    return tk


def _utc_now(now_utc: dt.datetime | None) -> dt.datetime:
    if now_utc is None:
        return dt.datetime.now(dt.timezone.utc)
    if now_utc.tzinfo is None:
        return now_utc.replace(tzinfo=dt.timezone.utc)
    return now_utc.astimezone(dt.timezone.utc)


def _fmt_utc(ts: dt.datetime) -> str:
    return ts.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def validate_ops_path(db_path: pathlib.Path) -> pathlib.Path:
    """Reject symlinked operational DB paths, non-system symlink ancestors, and symlink sidecars."""
    target = pathlib.Path(db_path).absolute()
    for anc in list(reversed(target.parents)) + [target]:
        if str(anc) in _SYSTEM_SYMLINK_PREFIXES:
            continue
        if anc.is_symlink():
            raise ValueError("unsafe proactive ops path: symlink disallowed")
    for suffix in _SQLITE_SIDECAR_SUFFIXES:
        sidecar = pathlib.Path(f"{target}{suffix}")
        if sidecar.is_symlink():
            raise ValueError("unsafe proactive ops sidecar: symlink disallowed")
    return target


class ProactiveOpsStore:
    """Isolated local operational SQLite store for Wave 5 shadow triggers and feedback."""

    def __init__(self, db_path: pathlib.Path) -> None:
        self.db_path = validate_ops_path(db_path)
        self.db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        validate_ops_path(self.db_path)
        try:
            fd = os.open(self.db_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
        self._init_db()

    @contextmanager
    def _connect(self, *, write: bool = False, initialize: bool = False):
        validate_ops_path(self.db_path)
        st = self.db_path.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise ValueError("unsafe proactive ops database file")
        mode = "rw" if write else "ro"
        conn = sqlite3.connect(
            self.db_path.absolute().as_uri() + "?mode=" + mode,
            uri=True,
            isolation_level=None,
        )
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout=15000")
            if write:
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("BEGIN IMMEDIATE")
            else:
                conn.execute("BEGIN")
            if not initialize and not self._schema_matches(conn):
                raise ValueError("proactive ops database belongs to another schema")
            yield conn
            if conn.in_transaction:
                conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _schema_matches(self, conn: sqlite3.Connection) -> bool:
        ver = conn.execute("PRAGMA user_version").fetchone()[0]
        if ver != SCHEMA_VERSION:
            return False
        has_meta = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'"
        ).fetchone()
        if has_meta is None:
            return False
        row = conn.execute("SELECT value FROM meta WHERE key = 'ops_kind'").fetchone()
        return row is not None and row["value"] == _OPS_KIND

    def _init_db(self) -> None:
        with self._connect(initialize=True) as conn:
            if self._schema_matches(conn):
                return
        with self._connect(write=True, initialize=True) as conn:
            if self._schema_matches(conn):
                return
            if conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                raise ValueError("proactive ops database belongs to another schema")
            for stmt in _DDL.split(";"):
                if stmt.strip():
                    conn.execute(stmt)
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('ops_kind', ?)",
                (_OPS_KIND,),
            )
            conn.execute("PRAGMA user_version = 1")
            if not self._schema_matches(conn):
                raise ValueError("proactive ops schema version mismatch")

    def evaluate_and_record(
        self,
        *,
        graph_id: str,
        trigger_kind: str,
        item_key: str,
        salience: float,
        now_utc: dt.datetime | None = None,
        shadow_only: bool = True,
        daily_budget: int = 5,
        cooldown_hours: float = 24.0,
        min_salience: float = 0.20,
        ignored_by_profile: bool = False,
    ) -> GateDecision:
        """Atomically evaluate snooze, noise, salience, cooldown, and daily budget, then log the event."""
        gid = _require_graph_id(graph_id)
        tk = _require_trigger(trigger_kind)
        key = _require_item_key(item_key)
        now = _utc_now(now_utc)
        now_iso = _fmt_utc(now)
        day_utc = now.strftime("%Y-%m-%d")
        score = float(salience)
        if not math.isfinite(score):
            raise ValueError("salience must be finite")
        is_shadow = bool(shadow_only)
        target_outcome = "would_deliver" if is_shadow else "delivered"
        cooldown_h = float(cooldown_hours)
        if not math.isfinite(cooldown_h) or cooldown_h < 0.0:
            raise ValueError("cooldown_hours must be finite and non-negative")
        try:
            cutoff_iso = _fmt_utc(now - dt.timedelta(hours=cooldown_h))
        except OverflowError as exc:
            raise ValueError("cooldown_hours out of range") from exc

        with self._connect(write=True) as conn:
            outcome = target_outcome
            reason = "admitted"
            if ignored_by_profile:
                outcome = "suppressed"
                reason = "ignored_by_profile"
            else:
                fb = conn.execute(
                    "SELECT signal, snooze_until_utc FROM feedback "
                    "WHERE graph_id = ? AND item_key = ? "
                    "ORDER BY acted_at_utc DESC, id DESC LIMIT 1",
                    (gid, key),
                ).fetchone()
                if fb is not None and fb["signal"] == "snooze" and fb["snooze_until_utc"] > now_iso:
                    outcome = "suppressed"
                    reason = "snoozed"
                elif fb is not None and fb["signal"] == "noise":
                    outcome = "suppressed"
                    reason = "noise_suppressed"
                elif score < float(min_salience):
                    outcome = "suppressed"
                    reason = "below_salience_threshold"
                else:
                    dup = conn.execute(
                        "SELECT 1 FROM shadow_events "
                        "WHERE graph_id = ? AND trigger_kind = ? AND item_key = ? "
                        "AND outcome = ? AND acted_at_utc > ? LIMIT 1",
                        (gid, tk, key, target_outcome, cutoff_iso),
                    ).fetchone()
                    if dup is not None:
                        outcome = "suppressed"
                        reason = "duplicate_cooldown"
                    else:
                        used = conn.execute(
                            "SELECT COUNT(*) FROM shadow_events "
                            "WHERE graph_id = ? AND trigger_kind = ? AND day_utc = ? AND outcome = ?",
                            (gid, tk, day_utc, target_outcome),
                        ).fetchone()[0]
                        if used >= max(0, int(daily_budget)):
                            outcome = "suppressed"
                            reason = "daily_budget_exceeded"

            conn.execute(
                "INSERT INTO shadow_events "
                "(graph_id, trigger_kind, item_key, outcome, reason, salience, shadow_only, acted_at_utc, day_utc) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (gid, tk, key, outcome, reason, score, int(is_shadow), now_iso, day_utc),
            )
        return GateDecision(
            outcome=outcome,
            reason=reason,
            item_key=key,
            salience=score,
            shadow_only=is_shadow,
        )

    def record_feedback(
        self,
        *,
        graph_id: str,
        item_key: str,
        signal: str,
        now_utc: dt.datetime | None = None,
        snooze_hours: float = 24.0,
    ) -> dict[str, str]:
        """Record an owner usefulness signal (`useful`, `noise`, `snooze`) isolated by `graph_id`.

        Feedback calibrates proactive attention only; even `useful` never confirms a fact in Markdown.
        """
        gid = _require_graph_id(graph_id)
        key = _require_item_key(item_key)
        sig = fold((signal or "").strip())
        if sig not in VALID_SIGNALS:
            raise ValueError(f"unsupported feedback signal: {signal!r}")
        now = _utc_now(now_utc)
        now_iso = _fmt_utc(now)
        snooze_until = ""
        if sig == "snooze":
            hours = float(snooze_hours)
            if not math.isfinite(hours) or hours <= 0.0:
                raise ValueError("snooze_hours must be finite and positive")
            try:
                snooze_until = _fmt_utc(now + dt.timedelta(hours=hours))
            except OverflowError as exc:
                raise ValueError("snooze_hours out of range") from exc
        with self._connect(write=True) as conn:
            conn.execute(
                "INSERT INTO feedback (graph_id, item_key, signal, acted_at_utc, snooze_until_utc) "
                "VALUES (?, ?, ?, ?, ?)",
                (gid, key, sig, now_iso, snooze_until),
            )
        return {
            "graph_id": gid,
            "item_key": key,
            "signal": sig,
            "acted_at_utc": now_iso,
            "snooze_until_utc": snooze_until,
        }

    def latest_feedback_map(self, graph_id: str) -> dict[str, dict[str, str]]:
        """Return latest feedback row per `item_key` strictly for `graph_id`."""
        gid = _require_graph_id(graph_id)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT item_key, signal, acted_at_utc, snooze_until_utc "
                "FROM feedback WHERE graph_id = ? "
                "ORDER BY acted_at_utc ASC, id ASC",
                (gid,),
            ).fetchall()
            out: dict[str, dict[str, str]] = {}
            for r in rows:
                out[r["item_key"]] = dict(r)
            return out

    def metrics(
        self,
        graph_id: str,
        *,
        now_utc: dt.datetime | None = None,
        days: int = 14,
    ) -> dict[str, object]:
        """Compute shadow/delivery and feedback quality metrics strictly for `graph_id`."""
        gid = _require_graph_id(graph_id)
        now = _utc_now(now_utc)
        window_days = max(1, int(days))
        try:
            since_iso = _fmt_utc(now - dt.timedelta(days=window_days))
        except OverflowError as exc:
            raise ValueError("days out of range") from exc
        with self._connect() as conn:
            shadow_events = conn.execute(
                "SELECT COUNT(*) FROM shadow_events "
                "WHERE graph_id = ? AND shadow_only = 1 AND acted_at_utc >= ?",
                (gid, since_iso),
            ).fetchone()[0]
            would_deliver = conn.execute(
                "SELECT COUNT(*) FROM shadow_events "
                "WHERE graph_id = ? AND outcome = 'would_deliver' AND acted_at_utc >= ?",
                (gid, since_iso),
            ).fetchone()[0]
            delivered = conn.execute(
                "SELECT COUNT(*) FROM shadow_events "
                "WHERE graph_id = ? AND outcome = 'delivered' AND acted_at_utc >= ?",
                (gid, since_iso),
            ).fetchone()[0]
            sup_rows = conn.execute(
                "SELECT reason, COUNT(*) AS cnt FROM shadow_events "
                "WHERE graph_id = ? AND outcome = 'suppressed' AND acted_at_utc >= ? "
                "GROUP BY reason ORDER BY reason ASC",
                (gid, since_iso),
            ).fetchall()
            suppressed_by_reason = {r["reason"]: int(r["cnt"]) for r in sup_rows}

            # Deduplicate feedback by latest signal per item_key within the window so repeated clicks
            # do not inflate usefulness or noise rates.
            fb_rows = conn.execute(
                "SELECT item_key, signal FROM feedback "
                "WHERE graph_id = ? AND acted_at_utc >= ? "
                "ORDER BY acted_at_utc ASC, id ASC",
                (gid, since_iso),
            ).fetchall()
            latest_by_item: dict[str, str] = {}
            for r in fb_rows:
                latest_by_item[r["item_key"]] = r["signal"]

        useful = sum(1 for sig in latest_by_item.values() if sig == "useful")
        noise = sum(1 for sig in latest_by_item.values() if sig == "noise")
        snoozed = sum(1 for sig in latest_by_item.values() if sig == "snooze")
        rated = useful + noise
        usefulness_rate = round(useful / rated, 4) if rated > 0 else None
        noise_rate = round(noise / rated, 4) if rated > 0 else None
        return {
            "graph_id": gid,
            "days": window_days,
            "shadow_events": int(shadow_events),
            "would_deliver": int(would_deliver),
            "delivered": int(delivered),
            "suppressed_by_reason": suppressed_by_reason,
            "useful": useful,
            "noise": noise,
            "snoozed": snoozed,
            "usefulness_rate": usefulness_rate,
            "noise_rate": noise_rate,
        }


def open_ops_store(data_dir: pathlib.Path, *, filename: str = "proactive_ops.sqlite") -> ProactiveOpsStore:
    """Open or initialize the local operational SQLite store inside `data_dir`."""
    base = pathlib.Path(data_dir)
    if base.is_symlink():
        raise ValueError("unsafe proactive ops directory: symlink disallowed")
    fname = (filename or "").strip()
    if not fname or "/" in fname or "\\" in fname or fname in (".", ".."):
        raise ValueError("unsafe proactive ops filename")
    return ProactiveOpsStore(base / fname)
