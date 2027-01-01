"""Numbers gained per day over 24 hours, 7 days and 30 days, for a whole site (XGROWTHPART).

Each post is compared with its OWN last reading before the window. The older sum took every stored post and subtracted
one single check, so whatever that check had not read (older X posts, the site's second account) came out as growth.
"""
from __future__ import annotations

import sqlite3

from database import platform_metrics

WINDOWS = (("24h", 24), ("7d", 168), ("30d", 720))


def rates(conn: sqlite3.Connection, code: str, metrics: dict[str, str]) -> dict:
    """``{"24h": {key: gained per day}, "7d": …, "30d": …}`` for ``{key: column}``; None where no reading is that old.

    A post with no reading before the window counts from zero when it was posted inside it. Otherwise it is an old post
    PawPoller found late, and only what it gained since its first reading counts.
    """
    spec = platform_metrics.BY_CODE[code]
    posted = platform_metrics._date_col(conn, spec.table)
    cols = list(metrics.values())
    reading = f"(SELECT id FROM {spec.snapshots} WHERE {spec.id_col} = s.{spec.id_col} {{}} LIMIT 1)"
    sql = (f"SELECT p.id, {f's.{posted}' if posted else 'NULL'}, {', '.join(f's.{c}, p.{c}, f.{c}' for c in cols)} "
           f"FROM {spec.table} s "
           f"LEFT JOIN {spec.snapshots} p ON p.id = {reading.format('AND polled_at <= ? ORDER BY polled_at DESC, id DESC')} "
           f"LEFT JOIN {spec.snapshots} f ON p.id IS NULL AND f.id = {reading.format('ORDER BY polled_at, id')}")
    out = {}
    for label, hours in WINDOWS:
        since = conn.execute("SELECT datetime('now', ?)", (f"-{hours} hours",)).fetchone()[0]
        gained, known = [0] * len(cols), False
        for row in conn.execute(sql, (since,)):
            known = known or row[0] is not None
            new = row[0] is None and platform_metrics.normalize_posted(row[1]) >= since
            for i in range(len(cols)):
                now, before, first = (row[2 + i * 3 + j] for j in range(3))
                start = 0 if new else before if row[0] is not None else first if first is not None else now
                gained[i] += (now or 0) - (start or 0)
        out[label] = {k: round(g / (hours / 24), 2) if known else None for k, g in zip(metrics, gained)}
    return out
