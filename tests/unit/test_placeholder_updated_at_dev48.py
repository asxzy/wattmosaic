"""dev.48 Engine B: placeholder rows stamp ``updated_at`` from the snapshot.

``/devices`` placeholder rows (known-unplaced and not-yet-estimated) were
built with ``updated_at=clock()`` per request, so ``/devices``, repeated
reads and ``/devices/{id}`` differed by the read instant while only the
published snapshot's ``computed_at`` was stable.  Placeholder rows now use
``snapshot.computed_at``; the fallback clock and real published estimates
are unchanged.
"""

from __future__ import annotations

import itertools
from datetime import timedelta
from types import SimpleNamespace

from wattmosaic_engine.core.snapshot import SnapshotMixin

from tests.unit.test_devices_inventory_dev41 import (
    COMPONENT,
    GALLERY,
    MAPPED,
    PLACED_BLANK,
    PLACED_STRIP,
    PLACED_TOILET,
    T0,
    _core,
    _mapped_estimate,
    _snapshot,
)


def test_placeholder_updated_at_is_snapshot_computed_at_and_stable(tmp_path) -> None:
    core, db = _core(tmp_path)
    try:
        # Make the wall clock advance on every call: placeholders must ignore it.
        ticks = itertools.count(1)
        core._clock = lambda: T0 + timedelta(seconds=next(ticks))  # noqa: SLF001

        first = {row.subject_id: row for row in core.devices_v3()}
        second = {row.subject_id: row for row in core.devices_v3()}
        placeholders = (
            GALLERY,
            PLACED_TOILET,
            PLACED_STRIP,
            PLACED_BLANK,
            COMPONENT,
        )
        for subject_id in placeholders:
            assert first[subject_id].updated_at == T0, subject_id
            assert second[subject_id] == first[subject_id], subject_id
            assert core.device_v3(subject_id) == first[subject_id], subject_id

        # The published snapshot itself stays untouched.
        assert [e.subject_id for e in core.snapshot_v3().device_estimates] == [MAPPED]
    finally:
        db.close()


def test_real_published_estimate_keeps_its_own_updated_at(tmp_path) -> None:
    core, db = _core(tmp_path)
    try:
        stored_at = T0 - timedelta(hours=3)
        stored = _mapped_estimate().model_copy(update={"updated_at": stored_at})
        core.snapshot_assembler.restore(_snapshot([stored]))
        rows = {row.subject_id: row for row in core.devices_v3()}
        assert rows[MAPPED].updated_at == stored_at
        assert rows[MAPPED].updated_at != T0
        # Placeholders still follow the snapshot computed_at (T0).
        assert rows[PLACED_TOILET].updated_at == T0
        assert rows[GALLERY].updated_at == T0
    finally:
        db.close()


def test_placeholder_updated_at_falls_back_to_clock_without_computed_at() -> None:
    fallback_now = T0 + timedelta(seconds=7)
    seen: list[int] = []

    class _Core(SnapshotMixin):
        def __init__(self, snapshot: object | None) -> None:
            self._snapshot = snapshot
            self._clock = lambda: (seen.append(1) or fallback_now)

        def _v3_snapshot(self) -> object | None:
            return self._snapshot

    # Snapshot without a usable computed_at keeps the existing clock fallback.
    assert _Core(SimpleNamespace(computed_at=None))._placeholder_updated_at() == fallback_now
    # No snapshot at all keeps the existing clock fallback too.
    assert _Core(None)._placeholder_updated_at() == fallback_now
    # A real computed_at wins and never calls the clock.
    seen.clear()
    stamp = T0 - timedelta(minutes=2)
    assert (
        _Core(SimpleNamespace(computed_at=stamp))._placeholder_updated_at() == stamp
    )
    assert seen == []
