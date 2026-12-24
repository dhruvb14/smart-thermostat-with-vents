// SPDX-License-Identifier: AGPL-3.0-or-later
import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { getSensorHealth, type StaleRoom } from "../api";
import { onStateChanged } from "../stateEvents";

/** Where the banner sends people for the full story (#782). */
export const MISCONFIGURED_SENSORS_ISSUE_URL =
  "https://github.com/dhruvb14/smart-thermostat-with-vents/issues/782";

const POLL_MS = 30_000;

/**
 * Room temperature-sensor lists that hold a sensor which is not a temperature
 * sensor (Issue #782).
 *
 * Before #782 a room accepted any `sensor.*` entity, so an install can carry a
 * humidity, battery or power sensor on a room's Temperature Sensors list from
 * before the upgrade. The engine now leaves such a sensor out of the room
 * average, and this banner names every room and sensor so the operator can
 * remove it. It is rendered once in `App.tsx` above every route, like the
 * vacation banner, and it has no Dismiss button on purpose: it goes away only
 * when the last such sensor is removed (or HA reports it as a temperature
 * again). It polls `/api/sensor-health` and rechecks at once when a room's
 * sensor list changes in this tab.
 */
export default function MisconfiguredSensorsBanner() {
  const [rooms, setRooms] = useState<StaleRoom[]>([]);
  const latestRequest = useRef(0);

  const load = useCallback(() => {
    // Only the newest response may land, so a slow poll started before a fix
    // cannot bring the banner back after the fix's own recheck cleared it.
    const request = ++latestRequest.current;
    getSensorHealth()
      .then((h) => {
        if (request !== latestRequest.current) return;
        setRooms(h.rooms.filter((r) => r.ignored_sensors.length > 0));
      })
      .catch(() => {
        /* network blip: keep what is shown */
      });
  }, []);

  useEffect(() => {
    load();
    const id = setInterval(load, POLL_MS);
    return () => clearInterval(id);
  }, [load]);
  useEffect(() => onStateChanged("room-sensors", load), [load]);

  if (rooms.length === 0) return null;
  const total = rooms.reduce((n, r) => n + r.ignored_sensors.length, 0);

  return (
    <div
      className="card"
      role="alert"
      data-testid="misconfigured-sensors-banner"
      style={{ borderLeft: "3px solid var(--orange)", marginBottom: "1rem" }}
    >
      <strong>
        ⚠ {total === 1 ? "A room sensor is" : `${total} room sensors are`} not measuring temperature
      </strong>
      <div className="text-sm" style={{ marginTop: ".5rem", color: "var(--gray-700)" }}>
        {total === 1 ? "This sensor is" : "These sensors are"} on a room&apos;s Temperature Sensors
        list but {total === 1 ? "does" : "do"} not report a temperature, so Plenum leaves{" "}
        {total === 1 ? "it" : "them"} out of the room temperature. Remove{" "}
        {total === 1 ? "it" : "them"} on the <Link to="/rooms">Rooms</Link> page (Configure sensors
        &amp; vents). This notice stays until{" "}
        {total === 1 ? "the sensor is removed" : "every one is removed"}.
      </div>
      <ul className="text-sm" style={{ margin: ".5rem 0 0", paddingLeft: "1.25rem" }}>
        {rooms.map((room) =>
          room.ignored_sensors.map((s) => (
            <li key={`${room.room_id}/${s.entity_id}`} style={{ marginBottom: ".25rem" }}>
              <strong>{room.room_name}</strong>: <code>{s.entity_id}</code>{" "}
              <span className="text-muted">({s.detail})</span>
            </li>
          ))
        )}
      </ul>
      <div className="text-sm" style={{ marginTop: ".5rem" }}>
        <a href={MISCONFIGURED_SENSORS_ISSUE_URL} target="_blank" rel="noreferrer">
          Why this changed
        </a>
      </div>
    </div>
  );
}
