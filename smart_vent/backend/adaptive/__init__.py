# SPDX-License-Identifier: AGPL-3.0-or-later
"""Adaptive vent control (Issue #808).

Plenum learns how each room heats, cools and drifts, then uses that to close a
room's vent early (so carry-over and leak land it on target) and to decide
whether a near-target room sits out another room's cycle.

- ``thermal``: the data shapes every part shares.
- ``constants``: the fixed numbers from the design (cap, thresholds, learning).
- ``recorder``: background samples of every room (the learning data).
- ``learner``: fits a ``RoomThermalModel`` per room and cycle type.
- ``predictor``: pure decisions the cycle engine asks for each tick.

The calling room always reaches target: nothing here may end, shorten or slow
a cycle to protect another room.
"""
