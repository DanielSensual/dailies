"""Budget governor: reserves worst-case cost before each request, settles at real cost."""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timedelta, timezone

from dailies import db

MODEL = "muse-ember-1.0"
MAX_INPUT_TOKENS = 190_000
PRICE_IN, PRICE_CACHED, PRICE_OUT = 0.10, 0.004, 0.50


class BudgetExceeded(Exception):
    pass


class TierExceeded(Exception):
    pass


def cost(input_tokens: int, cached_tokens: int, output_tokens: int) -> float:
    return ((input_tokens - cached_tokens) * PRICE_IN + cached_tokens * PRICE_CACHED + output_tokens * PRICE_OUT) / 1e6


def _as_int(value) -> int:
    if value is None:
        return 0
    return int(value)


class Governor:
    def __init__(self, work: str, cap_usd: float = 9.00, stale_after: float = 900.0):
        self.work = work
        self.cap_usd = float(cap_usd)
        self.stale_after = float(stale_after)
        self._lock = threading.Lock()
        db.connect(work).close()
        self._conn = sqlite3.connect(db.db_path(work), timeout=60, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=self.stale_after)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute(
                    "UPDATE ledger SET status='unknown', cost_usd=reserved_usd, reserved_usd=0"
                    " WHERE status='reserved' AND ts <= ?",
                    (cutoff,),
                )
                self._conn.execute("COMMIT")
            except Exception:
                try:
                    self._conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise

    def _spent_locked(self) -> float:
        row = self._conn.execute("SELECT COALESCE(SUM(cost_usd), 0) AS s FROM ledger").fetchone()
        return float(row["s"] or 0)

    def _reserved_locked(self) -> float:
        row = self._conn.execute(
            "SELECT COALESCE(SUM(reserved_usd), 0) AS s FROM ledger WHERE status='reserved'"
        ).fetchone()
        return float(row["s"] or 0)

    def reserve(self, stage: str, ref: str, est_input_tokens: int, max_output_tokens: int) -> int:
        if est_input_tokens > MAX_INPUT_TOKENS:
            raise TierExceeded(f"input estimate {est_input_tokens} exceeds tier limit {MAX_INPUT_TOKENS}")
        worst = cost(est_input_tokens, 0, max_output_tokens)
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                if self._spent_locked() + self._reserved_locked() + worst > self.cap_usd + 1e-9:
                    raise BudgetExceeded("budget cap would be exceeded")
                cur = self._conn.execute(
                    "INSERT INTO ledger (ts, stage, ref, model, status, est_input_tokens, max_output_tokens, reserved_usd)"
                    " VALUES (?,?,?,?,?,?,?,?)",
                    (db.now(), stage, ref, MODEL, "reserved", int(est_input_tokens), int(max_output_tokens), float(worst)),
                )
                self._conn.execute("COMMIT")
                return int(cur.lastrowid)
            except Exception:
                try:
                    self._conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise

    def settle(self, reservation_id: int, usage: dict | None, *, status: str = "ok",
               response_id: str | None = None, latency: float | None = None, error: str | None = None) -> float:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute("SELECT * FROM ledger WHERE id=?", (int(reservation_id),)).fetchone()
                if row is None:
                    raise ValueError(f"unknown reservation {reservation_id}")
                if status == "ok":
                    u = usage or {}
                    input_tokens = _as_int(u.get("input_tokens", 0))
                    output_tokens = _as_int(u.get("output_tokens", 0))
                    inp_details = u.get("input_tokens_details") or {}
                    out_details = u.get("output_tokens_details") or {}
                    cached_tokens = _as_int(inp_details.get("cached_tokens", 0)) if isinstance(inp_details, dict) else 0
                    reasoning_tokens = _as_int(out_details.get("reasoning_tokens", 0)) if isinstance(out_details, dict) else 0
                    c = cost(input_tokens, cached_tokens, output_tokens)
                    self._conn.execute(
                        "UPDATE ledger SET status=?, input_tokens=?, cached_tokens=?, output_tokens=?, reasoning_tokens=?,"
                        " cost_usd=?, reserved_usd=0, response_id=?, latency=?, error=? WHERE id=?",
                        ("ok", input_tokens, cached_tokens, output_tokens, reasoning_tokens, float(c),
                         response_id, latency, error, int(reservation_id)),
                    )
                    self._conn.execute("COMMIT")
                    return float(c)
                elif status == "failed":
                    self._conn.execute(
                        "UPDATE ledger SET status=?, cost_usd=?, reserved_usd=0, response_id=?, latency=?, error=? WHERE id=?",
                        ("failed", 0.0, response_id, latency, error, int(reservation_id)),
                    )
                    self._conn.execute("COMMIT")
                    return 0.0
                elif status == "unknown":
                    c = float(row["reserved_usd"] or 0)
                    self._conn.execute(
                        "UPDATE ledger SET status=?, cost_usd=?, reserved_usd=0, response_id=?, latency=?, error=? WHERE id=?",
                        ("unknown", c, response_id, latency, error, int(reservation_id)),
                    )
                    self._conn.execute("COMMIT")
                    return float(c)
                else:
                    raise ValueError(f"invalid status {status!r}")
            except Exception:
                try:
                    self._conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise

    def record(self, stage: str, ref: str, *, input_tokens: int, cached_tokens: int, output_tokens: int,
               reasoning_tokens: int = 0, note: str | None = None) -> float:
        c = cost(int(input_tokens), int(cached_tokens), int(output_tokens))
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute(
                    "INSERT INTO ledger (ts, stage, ref, model, status, input_tokens, cached_tokens, output_tokens,"
                    " reasoning_tokens, cost_usd, reserved_usd, note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (db.now(), stage, ref, MODEL, "external", int(input_tokens), int(cached_tokens),
                     int(output_tokens), int(reasoning_tokens), float(c), 0.0, note),
                )
                self._conn.execute("COMMIT")
            except Exception:
                try:
                    self._conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise
        return float(c)

    def spent(self) -> float:
        with self._lock:
            return float(self._spent_locked())

    def reserved(self) -> float:
        with self._lock:
            return float(self._reserved_locked())

    def remaining(self) -> float:
        with self._lock:
            return float(self.cap_usd - self._spent_locked() - self._reserved_locked())

    def summary(self) -> dict:
        with self._lock:
            rows = self._conn.execute(
                "SELECT stage, input_tokens, cached_tokens, output_tokens, reasoning_tokens, cost_usd"
                " FROM ledger WHERE status != 'reserved'"
            ).fetchall()
            per_stage: dict[str, dict] = {}
            total = {"calls": 0, "input_tokens": 0, "cached_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0, "cost_usd": 0.0}
            for r in rows:
                stage = str(r["stage"])
                entry = per_stage.setdefault(stage, {"calls": 0, "input_tokens": 0, "cached_tokens": 0,
                                                   "output_tokens": 0, "reasoning_tokens": 0, "cost_usd": 0.0})
                entry["calls"] += 1
                entry["input_tokens"] += int(r["input_tokens"] or 0)
                entry["cached_tokens"] += int(r["cached_tokens"] or 0)
                entry["output_tokens"] += int(r["output_tokens"] or 0)
                entry["reasoning_tokens"] += int(r["reasoning_tokens"] or 0)
                entry["cost_usd"] += float(r["cost_usd"] or 0)
                total["calls"] += 1
                total["input_tokens"] += int(r["input_tokens"] or 0)
                total["cached_tokens"] += int(r["cached_tokens"] or 0)
                total["output_tokens"] += int(r["output_tokens"] or 0)
                total["reasoning_tokens"] += int(r["reasoning_tokens"] or 0)
                total["cost_usd"] += float(r["cost_usd"] or 0)
            spent_usd = float(self._spent_locked())
            reserved_usd = float(self._reserved_locked())
            remaining_usd = float(self.cap_usd - spent_usd - reserved_usd)
            result: dict = dict(per_stage)
            result["total"] = total
            result["cap_usd"] = float(self.cap_usd)
            result["spent_usd"] = spent_usd
            result["reserved_usd"] = reserved_usd
            result["remaining_usd"] = remaining_usd
            return result

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass
