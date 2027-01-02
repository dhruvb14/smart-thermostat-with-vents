# Plenum Beta — Changelog

## 0.46.0-beta.8 — building toward v0.46.0

> ⚠️ **Beta channel.** Tracks the tip of `main` and may be unstable. For a
> production install, use the **Plenum** (stable) add-on. Everything below is
> heading for the next stable release (v0.46.0).

**Landed on beta since v0.45.0:**

- ci: fix image name case and release skip after the repository rename ([#830](https://github.com/dhruvb14/Plenum/pull/830))
- Warn when a leaky vent often overheats or overcools a room ([#831](https://github.com/dhruvb14/Plenum/pull/831))
- Adaptive vent control: learn each room's drift and close vents early (off by default) ([#832](https://github.com/dhruvb14/Plenum/pull/832))
- Log a reason when a vent command fails with a blank error ([#833](https://github.com/dhruvb14/Plenum/pull/833))
- Accept plenum_external_url as a trusted Origin so live updates work behind a proxy ([#834](https://github.com/dhruvb14/Plenum/pull/834))
- Report the running version in the API and MCP, with an update-available banner ([#835](https://github.com/dhruvb14/Plenum/pull/835))
- Adaptive vents: treat a learned open rate of 0 or less as not learned yet ([#837](https://github.com/dhruvb14/Plenum/pull/837))
- Adaptive vents: learn idle drift during fan circulation, and say why it is still the default ([#839](https://github.com/dhruvb14/Plenum/pull/839))
