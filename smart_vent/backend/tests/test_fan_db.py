# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fan purge / circulation persistence (Issue #779): the nine thermostat
columns and the ``fan_runs`` table."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import aiosqlite
import pytest
import pytest_asyncio

from backend import db
from backend.models import FanRun, ThermostatConfig

T = "climate.t"
NOW = datetime(2099, 1, 2, 3, 4, 5, tzinfo=UTC)


@pytest_asyncio.fixture
async def conn() -> AsyncIterator[aiosqlite.Connection]:
    c = await aiosqlite.connect(":memory:")
    c.row_factory = aiosqlite.Row
    await db.init_db(c)
    try:
        yield c
    finally:
        await c.close()


def _run(run_id: str = "run-1", **kw) -> FanRun:
    base = FanRun(
        id=run_id,
        thermostat_entity_id=T,
        kind="purge",
        started_at=NOW,
        planned_end_at=NOW + timedelta(minutes=5),
        fan_mode_on="on",
        fan_mode_before="auto",
        cycle_id="cycle-1",
        direction="cooling",
    )
    return replace(base, **kw)


class TestThermostatColumns:
    async def test_round_trip(self, conn) -> None:
        tc = ThermostatConfig(
            thermostat_entity_id=T,
            fan_purge_heat_min=4,
            fan_purge_cool_min=3,
            fan_purge_max_humidity=None,
            fan_circulation_min=10,
            fan_circulation_idle_min=45,
            fan_circulation_quiet_start="22:00",
            fan_circulation_quiet_end="07:00",
            fan_circulation_in_vacation=True,
            fan_on_mode="on",
        )
        await db.upsert_thermostat_config(conn, tc)
        got = await db.get_thermostat_config(conn, T)
        assert (
            got.fan_purge_heat_min,
            got.fan_purge_cool_min,
            got.fan_purge_max_humidity,
            got.fan_circulation_min,
            got.fan_circulation_idle_min,
            got.fan_circulation_quiet_start,
            got.fan_circulation_quiet_end,
            got.fan_circulation_in_vacation,
            got.fan_on_mode,
        ) == (4, 3, None, 10, 45, "22:00", "07:00", True, "on")

    async def test_defaults_for_a_fresh_row(self, conn) -> None:
        await db.upsert_thermostat_config(conn, ThermostatConfig(thermostat_entity_id=T))
        got = await db.get_thermostat_config(conn, T)
        assert got.fan_purge_max_humidity == 60
        assert got.fan_circulation_idle_min == 60
        assert got.fan_circulation_in_vacation is False

    def test_an_old_schema_row_reads_the_defaults(self) -> None:
        class _Row(dict):
            def keys(self):
                return list(super().keys())

        base = ThermostatConfig(thermostat_entity_id=T)
        row = _Row(
            {
                k: v
                for k, v in base.__dict__.items()
                if not k.startswith("fan_") and k != "eco_suspend_until"
            }
        )
        row["vacation_safety_cycles"] = 1
        tc = db._row_to_tc(row)
        assert (tc.fan_purge_heat_min, tc.fan_purge_max_humidity, tc.fan_circulation_idle_min) == (
            0,
            60,
            60,
        )
        assert tc.fan_circulation_quiet_start is None and tc.fan_on_mode is None
        # Fan cooling during the cooling lockout (Issue #805): off, 20 min cap.
        assert tc.fan_lockout_cooling_enabled is False
        assert (
            tc.fan_lockout_cooling_check_min,
            tc.fan_lockout_cooling_min_drop,
            tc.fan_lockout_cooling_trial_min,
            tc.fan_lockout_cooling_backoff_min,
        ) == (10, 0.3, 20, 60)

    def test_a_null_integer_column_reads_its_default(self) -> None:
        class _Row(dict):
            def keys(self):
                return list(super().keys())

        base = ThermostatConfig(thermostat_entity_id=T)
        row = _Row({k: v for k, v in base.__dict__.items() if k != "eco_suspend_until"})
        row["vacation_safety_cycles"] = 1
        row["fan_circulation_idle_min"] = None
        row["fan_purge_max_humidity"] = None
        row["fan_lockout_cooling_min_drop"] = None
        tc = db._row_to_tc(row)
        assert tc.fan_lockout_cooling_min_drop == 0.3
        assert tc.fan_circulation_idle_min == 60
        assert tc.fan_purge_max_humidity is None, "NULL humidity means no limit"


class TestFanRuns:
    async def test_insert_read_update_and_close(self, conn) -> None:
        await db.insert_fan_run(conn, _run())
        (run,) = await db.get_open_fan_runs(conn, T)
        assert run.started_at == NOW and run.held_vents == [] and run.ended_at is None
        assert (run.kind, run.direction, run.cycle_id) == ("purge", "cooling", "cycle-1")
        await db.update_fan_run_held_vents(conn, "run-1", ["cover.a", "cover.b"])
        (run,) = await db.get_open_fan_runs(conn, T)
        assert run.held_vents == ["cover.a", "cover.b"]
        assert await db.get_latest_fan_run_end(conn, T) is None
        await db.close_fan_run(conn, "run-1", NOW + timedelta(minutes=5), "completed")
        assert await db.get_open_fan_runs(conn, T) == []
        assert await db.get_latest_fan_run_end(conn, T) == NOW + timedelta(minutes=5)
        # Closing twice keeps the first end.
        await db.close_fan_run(conn, "run-1", NOW + timedelta(hours=1), "again")
        assert await db.get_latest_fan_run_end(conn, T) == NOW + timedelta(minutes=5)

    async def test_open_runs_are_newest_first_and_per_thermostat(self, conn) -> None:
        await db.insert_fan_run(conn, _run("old", started_at=NOW - timedelta(hours=1)))
        await db.insert_fan_run(conn, _run("new"))
        await db.insert_fan_run(conn, _run("other", thermostat_entity_id="climate.other"))
        assert [r.id for r in await db.get_open_fan_runs(conn, T)] == ["new", "old"]

    @pytest.mark.parametrize("blob", ["{not json", '{"a": 1}', "null", '["cover.a", 3, null]'])
    async def test_a_malformed_held_vents_blob_decodes_safely(self, conn, blob) -> None:
        await db.insert_fan_run(conn, _run())
        await conn.execute("UPDATE fan_runs SET held_vents=?", (blob,))
        (run,) = await db.get_open_fan_runs(conn, T)
        assert run.held_vents == (["cover.a"] if blob.startswith("[") else [])

    async def test_purge_deletes_only_old_closed_runs(self, conn) -> None:
        old = datetime.now(UTC) - timedelta(days=40)
        await db.insert_fan_run(conn, _run("old-closed", started_at=old))
        await db.close_fan_run(conn, "old-closed", old + timedelta(minutes=5), "completed")
        await db.insert_fan_run(conn, _run("old-open", started_at=old))
        await db.insert_fan_run(conn, _run("recent", started_at=datetime.now(UTC)))
        await db.close_fan_run(conn, "recent", datetime.now(UTC), "completed")
        assert await db.purge_fan_runs(conn, 30) == 1
        async with conn.execute("SELECT id FROM fan_runs ORDER BY id") as cur:
            assert [r[0] for r in await cur.fetchall()] == ["old-open", "recent"]
