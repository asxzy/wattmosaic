# Owner light-off fixture (2026-12-25 04:27Z)

Provenance: sanitised subset of the read-only live dev.14 export at
`/Users/asxzy/src/wattmosaic/data/raw/owner-light-off-2026-12-25/`
(DB opened `mode=ro`; API token from `/data/options.json` was never printed or
stored). Created for Item 61 tests in `tests/unit/test_grouping_owner_light_off_2026_12_25.py`.

Contents of `owner_light_off.json`:
- `owner_toggles`: the 16 recorded on→off `ha_events_v3` rows during
  04:27:19–04:28:12Z with original `observed_at`, states, 6-char context suffix
  (all 16 recorded `context_id`s are distinct; the full ids are long random
  tokens and not needed), `context_parent_id` and `linked` flag (1 for the 3
  linked lights, 0 for the other 13). The garage opener off↔unavailable
  flicker is excluded.
- `reader_steps`: the recorded `event_evidence` rows overlapping 04:20–04:35Z
  with `evidence_id`, `reader_id`, `window_start` (first pre-window ring
  sample, about `onset_lo - pre_s`), `window_end` (window open time +
  `post_s` 120 s), baseline, sigma, numeric `delta_w`, quality flags,
  topology version and `finalized`. The P3 detector's own `[onset_lo,
  onset_hi]` bounds and the live sub-event `observed_at`/uncertainty are not
  stored in these rows; the recorded live sub-events had `observed_at =
  onset_lo = last_pre - 30 s` and `onset_hi = first_post`, so the interval is
  the detector's conservative confirmation envelope, not the HA change time.
- `links`: the 4 relevant `ha_entity_links` rows (3 toggled lights plus the
  untouched `upstairs_hallway_upstairs_hallway_strip_light`).
- `mapping_edges`: the relevant `mapping_edges` rows (retired placeholder
  edges for the 3 linked toggled devices, active edges for related readers).
- `untouched_device`: the linked device that was never toggled
  (`dev_auto_upstairs_hallway_upstairs_hallway_strip_light`).

No tokens, passwords, DB copies or unrelated household data are included.
