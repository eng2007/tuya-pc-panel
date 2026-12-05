#!/usr/bin/env python3
"""
История значений DP — SQLite.

Одна таблица, никаких зависимостей. Пишет фоновый опрос раз в N секунд,
читает HTTP-поток. Значения хранятся «как пришли» (сырые целые), масштаб
(`scale`) применяется на выдаче — чтобы смена спеки не портила старые точки.

    db.add("dev123", {"1": 235, "2": 401})      # {dp_id: value}
    db.query("dev123", "1", start, end, step)   # агрегированные точки
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    device_id TEXT    NOT NULL,
    dp        TEXT    NOT NULL,
    ts        INTEGER NOT NULL,      -- unix, секунды
    num       REAL,                  -- числовое значение (сырое)
    txt       TEXT,                  -- строковое значение
    PRIMARY KEY (device_id, dp, ts)
);
CREATE INDEX IF NOT EXISTS idx_samples_dev_dp_ts ON samples(device_id, dp, ts);
CREATE INDEX IF NOT EXISTS idx_samples_ts ON samples(ts);
"""


class History:
    def __init__(self, path: str, keep_days: int = 120):
        self.path = path
        self.keep_days = keep_days
        self._lock = threading.Lock()
        d = os.path.dirname(os.path.abspath(path))
        if d:
            os.makedirs(d, exist_ok=True)
        with self._conn() as c:
            # journal_mode меняется ОДИН раз на базу: pragma требует
            # эксклюзивной блокировки, и вызов на каждом соединении вешает БД
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(SCHEMA)

    # ---------------------------------------------------------------- infra

    @contextlib.contextmanager
    def _conn(self):
        """Соединение как контекстный менеджер: коммит и **закрытие**.

        Раньше здесь возвращался голый `sqlite3.Connection`, а `with conn`
        у sqlite3 только коммитит транзакцию и не закрывает файл. На Windows
        это держало `history.db`, `-wal` и `-shm` открытыми до сборки мусора.
        """
        c = sqlite3.connect(self.path, timeout=15)
        try:
            c.execute("PRAGMA busy_timeout=15000")
            c.execute("PRAGMA synchronous=NORMAL")
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()

    # ---------------------------------------------------------------- write

    @staticmethod
    def _row(device_id: str, dp: str, ts: int, val):
        if isinstance(val, bool):
            return (device_id, str(dp), ts, 1.0 if val else 0.0, "on" if val else "off")
        if isinstance(val, (int, float)):
            return (device_id, str(dp), ts, float(val), None)
        if isinstance(val, str):
            return (device_id, str(dp), ts, None, val[:120])
        return None

    def add(self, device_id: str, dps: dict, ts: int | None = None) -> int:
        """Записать срез одного устройства {dp_id: value}."""
        ts = int(ts or time.time())
        rows = [r for r in (self._row(device_id, dp, ts, v) for dp, v in dps.items()) if r]
        return self.bulk_add(rows)

    def add_many(self, by_device: dict[str, dict], ts: int | None = None) -> int:
        """Записать срез сразу по всем устройствам: {device_id: {dp: value}}."""
        ts = int(ts or time.time())
        rows = []
        for dev_id, dps in by_device.items():
            for dp, val in dps.items():
                r = self._row(dev_id, dp, ts, val)
                if r:
                    rows.append(r)
        return self.bulk_add(rows)

    def prune(self) -> int:
        cutoff = int(time.time()) - self.keep_days * 86400
        with self._lock, self._conn() as c:
            cur = c.execute("DELETE FROM samples WHERE ts < ?", (cutoff,))
            return cur.rowcount

    def bulk_add(self, rows: list[tuple[str, str, int, float | None, str | None]]) -> int:
        """Пакетная запись готовых строк (device_id, dp, ts, num, txt)."""
        if not rows:
            return 0
        with self._lock, self._conn() as c:
            c.executemany(
                "INSERT OR REPLACE INTO samples(device_id, dp, ts, num, txt) VALUES (?,?,?,?,?)",
                rows,
            )
        return len(rows)

    # ---------------------------------------------------------------- read

    def bounds(self, device_id: str, dp: str) -> tuple[int, int, int]:
        """(первая точка, последняя точка, количество) — чтобы понять «за всё время»."""
        with self._conn() as c:
            row = c.execute(
                "SELECT MIN(ts), MAX(ts), COUNT(*) FROM samples "
                "WHERE device_id=? AND dp=? AND num IS NOT NULL",
                (device_id, dp),
            ).fetchone()
        return int(row[0] or 0), int(row[1] or 0), int(row[2] or 0)

    def numeric_dps(self, device_id: str) -> list[str]:
        """Какие DP вообще есть в базе — на случай, если спека пропала."""
        with self._conn() as c:
            rows = c.execute(
                "SELECT dp, COUNT(*) n FROM samples WHERE device_id=? AND num IS NOT NULL "
                "GROUP BY dp ORDER BY n DESC",
                (device_id,),
            ).fetchall()
        return [r[0] for r in rows]

    def query(self, device_id: str, dp: str, start: int, end: int, step: int) -> list[tuple[int, float]]:
        """Средние по корзинам `step` секунд."""
        step = max(1, int(step))
        with self._conn() as c:
            rows = c.execute(
                "SELECT (ts / ?) * ? AS bucket, AVG(num) "
                "FROM samples WHERE device_id=? AND dp=? AND num IS NOT NULL "
                "AND ts >= ? AND ts <= ? GROUP BY bucket ORDER BY bucket",
                (step, step, device_id, str(dp), start, end),
            ).fetchall()
        return [(int(b), float(v)) for b, v in rows]

    def raw(self, device_id: str, dp: str, start: int, end: int, limit: int = 20000) -> list[tuple[int, float]]:
        """Сырые точки без агрегации — нужны для интегрирования мощности."""
        with self._conn() as c:
            rows = c.execute(
                "SELECT ts, num FROM samples WHERE device_id=? AND dp=? AND num IS NOT NULL "
                "AND ts >= ? AND ts <= ? ORDER BY ts ASC LIMIT ?",
                (device_id, str(dp), start, end, limit),
            ).fetchall()
        return [(int(t), float(v)) for t, v in rows]

    def first_last(self, device_id: str, dp: str, start: int, end: int) -> tuple[float | None, float | None]:
        """Первое и последнее значение в интервале — для накопительных счётчиков
        (add_ele): разница даёт расход за период."""
        with self._conn() as c:
            a = c.execute(
                "SELECT num FROM samples WHERE device_id=? AND dp=? AND num IS NOT NULL "
                "AND ts >= ? AND ts <= ? ORDER BY ts ASC LIMIT 1",
                (device_id, str(dp), start, end),
            ).fetchone()
            b = c.execute(
                "SELECT num FROM samples WHERE device_id=? AND dp=? AND num IS NOT NULL "
                "AND ts >= ? AND ts <= ? ORDER BY ts DESC LIMIT 1",
                (device_id, str(dp), start, end),
            ).fetchone()
        return (a[0] if a else None, b[0] if b else None)

    def stats(self, device_id: str, dp: str, start: int, end: int) -> dict:
        with self._conn() as c:
            row = c.execute(
                "SELECT MIN(num), MAX(num), AVG(num), COUNT(*) FROM samples "
                "WHERE device_id=? AND dp=? AND num IS NOT NULL AND ts >= ? AND ts <= ?",
                (device_id, str(dp), start, end),
            ).fetchone()
        return {
            "min": row[0],
            "max": row[1],
            "avg": row[2],
            "count": int(row[3] or 0),
        }

    def total(self) -> int:
        with self._conn() as c:
            return int(c.execute("SELECT COUNT(*) FROM samples").fetchone()[0])
