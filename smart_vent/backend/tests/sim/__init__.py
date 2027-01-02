# SPDX-License-Identifier: AGPL-3.0-or-later
"""Room-physics simulator for the adaptive vent control scenarios (Issue #808).

``room_sim`` drives the real ``CycleEngine`` against the integration tests'
fake Home Assistant, one simulated minute per tick on a fake clock.
"""
