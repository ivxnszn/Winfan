"""Local-only SQLite telemetry with bounded detail and compact rollups."""

from __future__ import annotations

import math
import os
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

RANGES = {"1H": 3600, "6H": 6 * 3600, "24H": 24 * 3600,
          "7D": 7 * 86400, "30D": 30 * 86400}

DETAIL_RETENTION_SECONDS = 24 * 3600
ROLLUP_RETENTION_SECONDS = 30 * 86400
ROLLUP_SECONDS = 60
NOMINAL_SAMPLE_INTERVAL = 2.0


def data_dir() -> Path:
    root = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "WinFan"
    root.mkdir(parents=True, exist_ok=True)
    return root


@dataclass
class SeriesPoint:
    ts: float
    value: float


class Telemetry:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (data_dir() / "telemetry.sqlite")
        self._db = sqlite3.connect(str(self.path))
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA busy_timeout=2000")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS samples ("
            " ts REAL NOT NULL, key TEXT NOT NULL, value REAL NOT NULL)")
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_samples ON samples (key, ts)")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS modes ("
            " ts REAL NOT NULL, mode TEXT NOT NULL)")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS sample_rollups ("
            " bucket_ts REAL NOT NULL, key TEXT NOT NULL,"
            " min_value REAL NOT NULL, max_value REAL NOT NULL,"
            " avg_value REAL NOT NULL, last_value REAL NOT NULL,"
            " sample_count INTEGER NOT NULL, duration_s REAL NOT NULL,"
            " last_ts REAL NOT NULL, max_ts REAL NOT NULL,"
            " PRIMARY KEY (bucket_ts, key))")
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_rollups"
            " ON sample_rollups (key, bucket_ts)")
        self._db.commit()
        self._last_prune = 0.0

    # --------------------------------------------------------------- writes
    def record(self, ts: float, values: dict[str, float]) -> None:
        timestamp = float(ts)
        if not math.isfinite(timestamp):
            raise ValueError("telemetry timestamp must be finite")
        clean_values = []
        for key, value in values.items():
            try:
                numeric = float(value)
            except (TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(numeric):
                clean_values.append((timestamp, str(key), numeric))
        self._db.executemany(
            "INSERT INTO samples (ts, key, value) VALUES (?, ?, ?)",
            clean_values)
        self._db.commit()
        if timestamp - self._last_prune > 3600:
            self._last_prune = timestamp
            self._rollup_and_prune(timestamp)

    def record_mode(self, ts: float, mode: str) -> None:
        timestamp = float(ts)
        if not math.isfinite(timestamp):
            raise ValueError("mode timestamp must be finite")
        self._db.execute(
            "INSERT INTO modes (ts, mode) VALUES (?, ?)",
            (timestamp, str(mode)))
        self._db.commit()

    def _rollup_and_prune(self, now: float) -> None:
        """Atomically aggregate expired detail before deleting it.

        The detail cutoff is minute-aligned, so a minute can never be partly
        present in both ``samples`` and ``sample_rollups``.
        """
        detail_cutoff = math.floor(
            (float(now) - DETAIL_RETENTION_SECONDS) / ROLLUP_SECONDS
        ) * ROLLUP_SECONDS
        rollup_cutoff = math.floor(
            (float(now) - ROLLUP_RETENTION_SECONDS) / ROLLUP_SECONDS
        ) * ROLLUP_SECONDS

        # Window ranks preserve both the latest value and the timestamp of the
        # peak while SQL performs the large aggregation in native code.
        self._db.execute(
            "WITH ranked AS ("
            " SELECT CAST(ts / 60 AS INTEGER) * 60 AS bucket_ts,"
            " key, value, ts,"
            " ROW_NUMBER() OVER ("
            "  PARTITION BY CAST(ts / 60 AS INTEGER), key"
            "  ORDER BY ts DESC) AS last_rank,"
            " ROW_NUMBER() OVER ("
            "  PARTITION BY CAST(ts / 60 AS INTEGER), key"
            "  ORDER BY value DESC, ts DESC) AS peak_rank"
            ", LEAD(ts) OVER ("
            "  PARTITION BY CAST(ts / 60 AS INTEGER), key"
            "  ORDER BY ts) AS next_ts"
            " FROM samples WHERE ts < ? AND ts >= ?"
            "), aggregated AS ("
            " SELECT bucket_ts, key, MIN(value) AS min_value,"
            " MAX(value) AS max_value, AVG(value) AS avg_value,"
            " MAX(CASE WHEN last_rank = 1 THEN value END) AS last_value,"
            " COUNT(*) AS sample_count,"
            " MIN(60.0, SUM(CASE"
            "  WHEN next_ts IS NULL THEN ?"
            "  WHEN next_ts - ts <= ? THEN next_ts - ts"
            "  ELSE ? END)) AS duration_s,"
            " MAX(ts) AS last_ts,"
            " MAX(CASE WHEN peak_rank = 1 THEN ts END) AS max_ts"
            " FROM ranked GROUP BY bucket_ts, key"
            ") INSERT OR REPLACE INTO sample_rollups ("
            " bucket_ts, key, min_value, max_value, avg_value, last_value,"
            " sample_count, duration_s, last_ts, max_ts)"
            " SELECT bucket_ts, key, min_value, max_value, avg_value,"
            " last_value, sample_count, duration_s, last_ts, max_ts"
            " FROM aggregated",
            (detail_cutoff, rollup_cutoff,
             NOMINAL_SAMPLE_INTERVAL,
             NOMINAL_SAMPLE_INTERVAL * 3.0,
             NOMINAL_SAMPLE_INTERVAL))
        self._db.execute("DELETE FROM samples WHERE ts < ?", (detail_cutoff,))
        self._db.execute(
            "DELETE FROM sample_rollups WHERE bucket_ts < ?", (rollup_cutoff,))
        self._db.execute("DELETE FROM modes WHERE ts < ?", (rollup_cutoff,))
        self._db.commit()

    # --------------------------------------------------------------- series
    def series(self, key: str, seconds: int, buckets: int = 240, *,
               now: float | None = None) -> list[SeriesPoint]:
        """Weighted display buckets spanning raw detail and 1-minute rollups."""
        end = time.time() if now is None else float(now)
        start = end - seconds
        width = max(1.0, seconds / max(1, buckets))

        # Each source row is (representative timestamp, average, sample count).
        source_rows: list[tuple[float, float, int]] = []
        raw_rows = self._db.execute(
            "SELECT CAST((ts - ?) / ? AS INTEGER) AS b, AVG(value),"
            " MAX(ts), COUNT(*) FROM samples"
            " WHERE key = ? AND ts >= ? AND ts <= ? GROUP BY b",
            (start, width, key, start, end)).fetchall()
        source_rows.extend(
            (float(last_ts), float(average), int(count))
            for _, average, last_ts, count in raw_rows)

        rollup_rows = self._db.execute(
            "SELECT last_ts, avg_value, sample_count FROM sample_rollups"
            " WHERE key = ? AND last_ts >= ? AND last_ts <= ?",
            (key, start, end)).fetchall()
        source_rows.extend(
            (float(last_ts), float(average), int(count))
            for last_ts, average, count in rollup_rows)

        combined: dict[int, list[float]] = {}
        for timestamp, average, count in source_rows:
            bucket = int((timestamp - start) / width)
            if bucket < 0 or bucket > buckets:
                continue
            aggregate = combined.setdefault(bucket, [0.0, 0.0, timestamp])
            aggregate[0] += average * count
            aggregate[1] += count
            aggregate[2] = max(aggregate[2], timestamp)
        return [
            SeriesPoint(ts=data[2], value=data[0] / data[1])
            for _, data in sorted(combined.items()) if data[1] > 0]

    def stats(self, key: str, seconds: int, *,
              now: float | None = None) -> dict:
        end = time.time() if now is None else float(now)
        start = end - seconds
        raw = self._db.execute(
            "SELECT MIN(value), AVG(value), MAX(value), COUNT(*)"
            " FROM samples WHERE key = ? AND ts >= ? AND ts <= ?",
            (key, start, end)).fetchone()
        raw_peak = self._db.execute(
            "SELECT ts FROM samples WHERE key = ? AND ts >= ? AND ts <= ?"
            " ORDER BY value DESC, ts DESC LIMIT 1",
            (key, start, end)).fetchone()

        rolled = self._db.execute(
            "SELECT MIN(min_value),"
            " SUM(avg_value * sample_count), MAX(max_value),"
            " SUM(sample_count) FROM sample_rollups"
            " WHERE key = ? AND last_ts >= ? AND last_ts <= ?",
            (key, start, end)).fetchone()
        rolled_peak = self._db.execute(
            "SELECT max_value, max_ts FROM sample_rollups"
            " WHERE key = ? AND last_ts >= ? AND last_ts <= ?"
            " ORDER BY max_value DESC, max_ts DESC LIMIT 1",
            (key, start, end)).fetchone()

        raw_count = int(raw[3] or 0)
        rolled_count = int(rolled[3] or 0)
        count = raw_count + rolled_count
        if count == 0:
            return {"min": None, "avg": None, "max": None,
                    "count": 0, "peak_ts": None}

        minimums = [value for value in (raw[0], rolled[0]) if value is not None]
        maximums = [value for value in (raw[2], rolled[2]) if value is not None]
        weighted_sum = ((float(raw[1]) * raw_count if raw_count else 0.0)
                        + (float(rolled[1]) if rolled_count else 0.0))
        maximum = max(maximums)

        peak_candidates: list[tuple[float, float]] = []
        if raw_count and raw_peak:
            peak_candidates.append((float(raw[2]), float(raw_peak[0])))
        if rolled_count and rolled_peak:
            peak_candidates.append((float(rolled_peak[0]), float(rolled_peak[1])))
        peak_ts = max(peak_candidates, key=lambda item: (item[0], item[1]))[1]
        return {
            "min": min(minimums),
            "avg": weighted_sum / count,
            "max": maximum,
            "count": count,
            "peak_ts": peak_ts,
        }

    # ------------------------------------------------------------- durations
    def _raw_duration(self, key: str, start: float, end: float,
                      predicate, sample_interval: float,
                      max_gap: float) -> float:
        rows = self._db.execute(
            "SELECT ts, value FROM samples"
            " WHERE key = ? AND ts >= ? AND ts <= ? ORDER BY ts",
            (key, start, end)).fetchall()
        previous = self._db.execute(
            "SELECT ts, value FROM samples"
            " WHERE key = ? AND ts < ? ORDER BY ts DESC LIMIT 1",
            (key, start)).fetchone()
        if previous is not None:
            rows.insert(0, previous)

        total = 0.0
        for index, (sample_ts, value) in enumerate(rows):
            if not (math.isfinite(float(sample_ts)) and
                    math.isfinite(float(value))):
                continue
            following_ts = (float(rows[index + 1][0])
                            if index + 1 < len(rows) else end)
            raw_interval = following_ts - float(sample_ts)
            if raw_interval <= 0:
                continue
            credited = (raw_interval if raw_interval <= max_gap
                        else min(sample_interval, raw_interval))
            interval_start = max(start, float(sample_ts))
            interval_end = min(end, float(sample_ts) + credited)
            duration = max(0.0, interval_end - interval_start)
            if duration and predicate(float(value)):
                total += duration
        return total

    @staticmethod
    def _duration_window(seconds: int, sample_interval: float,
                         now: float | None, max_gap: float | None
                         ) -> tuple[float, float, float]:
        if seconds <= 0 or sample_interval <= 0:
            return 0.0, 0.0, sample_interval
        end = time.time() if now is None else float(now)
        if not math.isfinite(end):
            raise ValueError("duration end time must be finite")
        gap = sample_interval * 3.0 if max_gap is None else float(max_gap)
        if gap <= 0 or not math.isfinite(gap):
            raise ValueError("max_gap must be finite and positive")
        return end - seconds, end, gap

    def recorded_seconds(self, key: str, seconds: int,
                         sample_interval: float = NOMINAL_SAMPLE_INTERVAL, *,
                         now: float | None = None,
                         max_gap: float | None = None) -> float:
        start, end, gap = self._duration_window(
            seconds, sample_interval, now, max_gap)
        if seconds <= 0:
            return 0.0
        raw = self._raw_duration(
            key, start, end, lambda _value: True, sample_interval, gap)
        rolled = self._db.execute(
            "SELECT COALESCE(SUM(duration_s), 0) FROM sample_rollups"
            " WHERE key = ? AND last_ts >= ? AND last_ts <= ?",
            (key, start, end)).fetchone()[0]
        return min(float(seconds), raw + float(rolled or 0.0))

    def seconds_above_bounds(self, key: str, threshold: float, seconds: int,
                             sample_interval: float = NOMINAL_SAMPLE_INTERVAL,
                             *, now: float | None = None,
                             max_gap: float | None = None
                             ) -> tuple[float, float]:
        """Return conservative (certain, possible) duration above a threshold.

        Raw detail is exact.  For a rollup, its full observed duration is
        certain only when ``min_value`` is above the threshold; it is possible
        when ``max_value`` reaches it.  This avoids inventing a distribution
        from a minute average.
        """
        if not math.isfinite(float(threshold)):
            raise ValueError("threshold must be finite")
        start, end, gap = self._duration_window(
            seconds, sample_interval, now, max_gap)
        if seconds <= 0:
            return 0.0, 0.0
        raw = self._raw_duration(
            key, start, end, lambda value: value >= threshold,
            sample_interval, gap)
        row = self._db.execute(
            "SELECT"
            " COALESCE(SUM(CASE WHEN min_value >= ? THEN duration_s ELSE 0 END), 0),"
            " COALESCE(SUM(CASE WHEN max_value >= ? THEN duration_s ELSE 0 END), 0)"
            " FROM sample_rollups"
            " WHERE key = ? AND last_ts >= ? AND last_ts <= ?",
            (threshold, threshold, key, start, end)).fetchone()
        certain = min(float(seconds), raw + float(row[0] or 0.0))
        possible = min(float(seconds), raw + float(row[1] or 0.0))
        return certain, max(certain, possible)

    def seconds_above(self, key: str, threshold: float, seconds: int,
                      sample_interval: float = NOMINAL_SAMPLE_INTERVAL, *,
                      now: float | None = None,
                      max_gap: float | None = None) -> float:
        """Return only the evidenced lower bound for long-range rollups."""
        return self.seconds_above_bounds(
            key, threshold, seconds, sample_interval,
            now=now, max_gap=max_gap)[0]

    def controlled_seconds(self, seconds: int, *, now: float | None = None) -> float:
        """Time represented by confirmed non-Auto mode events."""
        end = time.time() if now is None else float(now)
        start = end - seconds
        rows = self._db.execute(
            "SELECT ts, mode FROM modes WHERE ts >= ? AND ts <= ? ORDER BY ts",
            (start, end)).fetchall()
        previous = self._db.execute(
            "SELECT mode FROM modes WHERE ts < ? ORDER BY ts DESC LIMIT 1",
            (start,)).fetchone()
        total = 0.0
        current_mode = previous[0] if previous else "auto"
        current_ts = start
        for timestamp, mode in rows:
            if current_mode != "auto":
                total += timestamp - current_ts
            current_mode, current_ts = mode, timestamp
        if current_mode != "auto":
            total += end - current_ts
        return max(0.0, min(float(seconds), total))

    # ------------------------------------------------------ settings/privacy
    def clear_history(self) -> dict[str, int]:
        """Delete samples, rollups, and mode events; return deleted counts."""
        deleted: dict[str, int] = {}
        for table in ("samples", "modes", "sample_rollups"):
            count = self._db.execute(
                f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            self._db.execute(f"DELETE FROM {table}")
            deleted[table] = int(count)
        self._db.commit()
        self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        try:
            self._db.execute("VACUUM")
        except sqlite3.OperationalError:
            # Another live read connection may temporarily prevent compaction;
            # rows are still deleted and a later clear can compact the file.
            pass
        self._last_prune = 0.0
        return deleted

    def storage_bytes(self) -> int:
        """Bytes used by the database plus its WAL and SHM sidecars."""
        total = 0
        for path in (self.path, Path(str(self.path) + "-wal"),
                     Path(str(self.path) + "-shm")):
            try:
                total += path.stat().st_size
            except OSError:
                pass
        return total

    def close(self) -> None:
        self._db.close()
