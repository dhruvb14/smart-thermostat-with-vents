# SPDX-License-Identifier: AGPL-3.0-or-later
"""
event_log has no row cap (Logs page day browsing).

It used to be trimmed to the newest 5000 rows every 100th insert (#299 fixed
an off-by-one in that trim). A busy house writes thousands of rows a day, so
the cap emptied the older days of the Logs page's 14-day strip. The day-based
retention purge (`purge_event_logs`) is now the only bound; this pins that
inserting past the old cap and past the old trim interval deletes nothing.
"""

from __future__ import annotations

import aiosqlite

from backend import db


async def _fresh_db() -> aiosqlite.Connection:
    conn = await aiosqlite.connect(":memory:")
    conn.row_factory = aiosqlite.Row
    await db.init_db(conn)
    return conn


async def _count(conn: aiosqlite.Connection) -> int:
    async with conn.execute("SELECT COUNT(*) AS c FROM event_log") as cur:
        row = await cur.fetchone()
    assert row is not None
    return int(row["c"])


class TestEventLogHasNoRowCap:
    async def test_inserts_past_the_old_cap_keep_every_row(self) -> None:
        conn = await _fresh_db()
        try:
            rows = [
                (f"2026-01-01T{i // 3600:02d}:{i // 60 % 60:02d}:{i % 60:02d}", f"m{i}")
                for i in range(5250)
            ]
            await conn.executemany(
                "INSERT INTO event_log(timestamp,level,category,message,details)"
                " VALUES(?, 'info', 'system', ?, NULL)",
                rows,
            )
            await conn.commit()
            # 100 more inserts cross rowid 5300, where the old trim would have
            # fired (every 100th insert) and cut the table back to 5000.
            for i in range(100):
                rowid = await db.insert_event_log(
                    conn, "2026-01-02T00:00:00", "info", "system", f"n{i}", None
                )
                assert rowid == 5251 + i
            assert await _count(conn) == 5350
            assert not hasattr(db, "_EVENT_LOG_MAX")
        finally:
            await conn.close()

    async def test_retention_purge_is_the_only_bound(self) -> None:
        conn = await _fresh_db()
        try:
            await db.insert_event_log(conn, "2000-01-01T00:00:00", "info", "system", "old", None)
            await db.insert_event_log(conn, "2999-01-01T00:00:00", "info", "system", "new", None)
            assert await db.purge_event_logs(conn, 7) == 1
            assert await _count(conn) == 1
        finally:
            await conn.close()
