# Plenum Beta — Changelog

## 0.45.0-beta.16 — building toward v0.45.0

> ⚠️ **Beta channel.** Tracks the tip of `main` and may be unstable. For a
> production install, use the **Plenum** (stable) add-on. Everything below is
> heading for the next stable release (v0.45.0).

**Landed on beta since v0.44.0:**

- chore(deps): consolidate 8 Dependabot updates ([#777](https://github.com/dhruvb14/smart-thermostat-with-vents/pull/777))
- Fan purge after cycles and idle air circulation ([#780](https://github.com/dhruvb14/smart-thermostat-with-vents/pull/780))
- fix(restore): close and clear the old WAL before swapping in a backup ([#783](https://github.com/dhruvb14/smart-thermostat-with-vents/pull/783))
- fix(restore): retire engines so a restore can't strand a cycle or fan run ([#797](https://github.com/dhruvb14/smart-thermostat-with-vents/pull/797))
- chore(deps): consolidate 9 Dependabot updates ([#798](https://github.com/dhruvb14/smart-thermostat-with-vents/pull/798))
- Thermostats page: collapsible sections with summaries (#786) ([#799](https://github.com/dhruvb14/smart-thermostat-with-vents/pull/799))
- CI: regenerate goldens first, verify only when they changed ([#801](https://github.com/dhruvb14/smart-thermostat-with-vents/pull/801))
- Keep non-temperature sensors out of room temperatures ([#802](https://github.com/dhruvb14/smart-thermostat-with-vents/pull/802))
- Add status badges and an Add to Home Assistant button to the README ([#804](https://github.com/dhruvb14/smart-thermostat-with-vents/pull/804))
- Run the fan in place of cooling when the outdoor lockout blocks the AC ([#807](https://github.com/dhruvb14/smart-thermostat-with-vents/pull/807))
- chore(deps): consolidate 7 Dependabot updates ([#816](https://github.com/dhruvb14/smart-thermostat-with-vents/pull/816))
- Serve the web UI and MCP ports over HTTPS with Home Assistant's certificate ([#818](https://github.com/dhruvb14/smart-thermostat-with-vents/pull/818))
- Add a nightly test of Plenum (Beta) in a real Home Assistant OS VM ([#822](https://github.com/dhruvb14/smart-thermostat-with-vents/pull/822))
- Hold backend and frontend test coverage at 100% with zero tolerance ([#823](https://github.com/dhruvb14/smart-thermostat-with-vents/pull/823))
- chore(deps): bump the npm_and_yarn group across 1 directory with 2 updates ([#824](https://github.com/dhruvb14/smart-thermostat-with-vents/pull/824))
