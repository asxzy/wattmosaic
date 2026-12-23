"""Single whole-home reader: three ACs, plug-metered TVs and unmetered loads.

One incoming reader that reports a 60 s average 45 s late (a cloud-polled
utility-meter bridge), two central ACs with ``binary_sensor`` runtime entities
(a third of their starts overlap), an outbuilding AC whose only signal is a
``climate`` mode (its compressor cycles unseen), eight TVs on single-subject
smart plugs nested under the reader, four fridges and random appliances.

Before the single-reader fixes every step was split evenly across all mapped
devices and the snapshot kept a device's last step as its power, so each
central AC was published about 2 kW off.  The engine must now learn each
running level and publish 0 W / the level from the runtime state.
"""

import random
from datetime import UTC, datetime, timedelta

HOURS = 8.0
TICK = 30.0          # record cadence; plugs report every tick
MAIN_EVERY = 2       # Emporia: one 60 s average every 2 ticks
LAG = 45.0           # Emporia delivery lag
rng = random.Random(11)
start = datetime(2026, 7, 1, tzinfo=UTC)
H = HOURS * 3600


def iso(t):
    return (start + timedelta(seconds=t)).isoformat()


def cycles(first, on_rng, off_rng, until):
    out, t = [], first
    while t < until:
        on = rng.uniform(*on_rng)
        out.append((t, t + on))
        t += on + rng.uniform(*off_rng)
    return out


HVAC_W = {"east_hvac": 3600.0, "west_hvac": 3700.0}
hvac_runs = {
    "east_hvac": cycles(900, (900, 1500), (900, 1800), H),
    "west_hvac": cycles(1800, (1200, 2000), (600, 1200), H),
}
east_starts = [a for a, _ in hvac_runs["east_hvac"]]
west = []
for k, (a, b) in enumerate(hvac_runs["west_hvac"]):
    if k % 3 == 0 and k // 3 < len(east_starts):
        a2 = east_starts[k // 3] + rng.uniform(-30, 30)
        west.append((a2, a2 + (b - a)))
    else:
        west.append((a, b))
west.sort()
merged = []
for a, b in west:
    if merged and a < merged[-1][1] + 120:
        continue
    merged.append((a, b))
hvac_runs["west_hvac"] = merged

OUT_COMP_W, OUT_FAN_W = 1200.0, 40.0
out_mode = [(1.0 * 3600, min(H, 6.5 * 3600))]
out_comp = []
for a, b in out_mode:
    t = a + 60
    while t < b:
        on = rng.uniform(420, 720)
        out_comp.append((t, min(b, t + on)))
        t += on + rng.uniform(360, 600)

TVS = {f"tv{i}": rng.choice([60, 90, 120, 150, 200]) for i in range(8)}
tv_runs = {tv: cycles(rng.uniform(0, 3 * 3600), (1800, 7200), (1800, 9000), H) for tv in TVS}

fridges = [cycles(rng.uniform(0, 1200), (600, 1100), (900, 1500), H) for _ in range(4)]
FRIDGE_W = [150, 120, 180, 90]
appliances = []
t = 0.0
while t < H:
    t += rng.expovariate(1 / 900)
    w, dur = rng.choice([(1200, 180), (1500, 200), (800, 600), (400, 1800), (2000, 300), (250, 3600)])
    appliances.append((t, t + dur * rng.uniform(0.6, 1.4), w))


def on(runs, t):
    return any(a <= t < b for a, b in runs)


def truth(t):
    p = {u: (HVAC_W[u] if on(r, t) else 0.0) for u, r in hvac_runs.items()}
    p["outbuilding_ac"] = (OUT_FAN_W if on(out_mode, t) else 0.0) + (OUT_COMP_W if on(out_comp, t) else 0.0)
    for tv, w in TVS.items():
        p[tv] = (w if on(tv_runs[tv], t) else 2.0)
    p["background"] = 700 + sum(w for r, w in zip(fridges, FRIDGE_W, strict=True) if on(r, t)) + \
        sum(w for a, b, w in appliances if a <= t < b)
    return p


def avg_total(t0, t1, n=12):
    acc = 0.0
    for k in range(n):
        tt = t0 + (k + 0.5) * (t1 - t0) / n
        acc += sum(truth(tt).values())
    return acc / n + rng.gauss(0, 20)


ENT = {"east_hvac": "binary_sensor.east_cooling", "west_hvac": "binary_sensor.west_cooling",
       "outbuilding_ac": "climate.outbuilding_sensibo"}
transitions = []
for u, runs in hvac_runs.items():
    for a, b in runs:
        transitions += [(a, ENT[u], "on"), (b, ENT[u], "off")]
for a, b in out_mode:
    transitions += [(a, ENT["outbuilding_ac"], "cool"), (b, ENT["outbuilding_ac"], "off")]
transitions.sort()

records, ti = [], 0
pending_main = []
for tick in range(1, int(H / TICK) + 1):
    t1 = tick * TICK
    msgs = []
    while ti < len(transitions) and transitions[ti][0] <= t1:
        te, ent, st = transitions[ti]
        ti += 1
        attrs = {"friendly_name": ent.split(".")[1]}
        if ent.startswith("binary_sensor"):
            attrs["device_class"] = "running"
        else:
            attrs["hvac_action"] = "cooling" if st == "cool" else "off"
        msgs.append({"entity_id": ent, "state": st, "attributes": attrs,
                     "context": {"id": f"c{te:.1f}{ent}", "parent_id": None, "user_id": None},
                     "last_changed": iso(te), "last_updated": iso(te), "observed_at": iso(te),
                     "received_at": iso(te + 1)})
    samples = {}
    tv_now = truth(t1 - 1)
    for tv in TVS:
        v = tv_now[tv] + rng.gauss(0, 0.5)
        samples[f"plug_{tv}"] = {"reader_id": f"plug_{tv}", "entity_id": f"sensor.{tv}_plug_power",
                                 "parent": "ct_main", "value_w": v, "value": v, "unit": "W",
                                 "state_timestamp": iso(t1), "received_at": iso(t1 + 0.2),
                                 "last_reported": iso(t1), "measurement_window_ms": 0.0,
                                 "quality": "good", "sequence": tick}
    if tick % MAIN_EVERY == 0:
        # window [t1-60, t1] averaged at the meter, reaching HA LAG s later
        pending_main.append((t1 + LAG, avg_total(t1 - TICK * MAIN_EVERY, t1)))
    while pending_main and pending_main[0][0] <= t1:
        _due, v = pending_main.pop(0)
        samples["ct_main"] = {"reader_id": "ct_main", "entity_id": "sensor.house_power", "parent": None,
                              "value_w": v, "value": v, "unit": "W", "state_timestamp": iso(t1),
                              "received_at": iso(t1), "last_reported": iso(t1),
                              "measurement_window_ms": TICK * MAIN_EVERY * 1000, "quality": "good",
                              "sequence": tick}
    records.append({"timestamp": iso(t1), "t_s": t1, "sequence": tick, "measurements": {},
                    "latest_measurements": {}, "ha_states": {}, "events": [], "ha_messages": msgs,
                    "reader_samples": samples})


from wattmosaic_engine.contracts.entities import PhysicalDevice  # noqa: E402
from wattmosaic_engine.realtime import EngineHarness  # noqa: E402

from tests.support.hb17_seed import declared_seed  # noqa: E402

DEVICES = ["east_hvac", "west_hvac", "outbuilding_ac", *TVS]
MAPPING = {
    "east_hvac": "ct_main",
    "west_hvac": "ct_main",
    "outbuilding_ac": "ct_main",
    **{tv: f"plug_{tv}" for tv in TVS},
}


def _configure(core):
    at = start - timedelta(days=1)
    for d in DEVICES:
        core.db.repos.entities.upsert_device(
            PhysicalDevice(device_id=d, name=d, origin="user", created_at=at)
        )
    for d in ("east_hvac", "west_hvac", "outbuilding_ac"):
        core.db.repos.entities.add_entity_link(
            {"entity_id": ENT[d], "target_kind": "device", "target_id": d,
             "role": "state", "valid_from": at, "declared_by": "user"}
        )
    for tv in TVS:
        core.db.repos.entities.upsert_endpoint(
            {"endpoint_id": f"plug_{tv}", "kind": "smart_plug", "entity_id": None,
             "scope": "single_subject", "scope_status": "confirmed", "scope_subject_id": tv,
             "enabled": True, "created_at": at}
        )


def _run_house():
    harness = EngineHarness.start(
        records, start_time=start, seed=declared_seed(records, devices=MAPPING), configure=_configure
    )
    late_err = {d: [] for d in DEVICES}
    statuses = {d: set() for d in DEVICES}
    try:
        for record in records:
            harness.feed(record)
            snap = harness.snapshot
            if snap is None:
                continue
            tr = truth(record["t_s"] - 30)
            for e in snap.device_estimates:
                if e.subject_id not in late_err:
                    continue
                statuses[e.subject_id].add(str(getattr(e.status, "value", e.status)))
                if e.point_w is not None and record["t_s"] >= H / 2:
                    late_err[e.subject_id].append(abs(e.point_w - tr[e.subject_id]))
        learner = getattr(harness.core, "_level_regression", None)
        levels = learner().levels() if learner is not None else {}
    finally:
        harness.close()
    mean = {d: (sum(v) / len(v) if v else None) for d, v in late_err.items()}
    return levels, mean, statuses


_RESULT = {}


def _result():
    if not _RESULT:
        _RESULT["v"] = _run_house()
    return _RESULT["v"]


def test_running_levels_are_learned_within_ten_percent() -> None:
    levels, _mean, _st = _result()
    assert "east_hvac" in levels and "west_hvac" in levels
    assert abs(levels["east_hvac"].watts - HVAC_W["east_hvac"]) < 0.10 * HVAC_W["east_hvac"]
    assert abs(levels["west_hvac"].watts - HVAC_W["west_hvac"]) < 0.10 * HVAC_W["west_hvac"]


def test_mode_only_device_learns_its_average_while_active() -> None:
    levels, _mean, _st = _result()
    duty = sum(b - a for a, b in out_comp) / sum(b - a for a, b in out_mode)
    true_avg = OUT_FAN_W + OUT_COMP_W * duty
    assert "outbuilding_ac" in levels
    assert abs(levels["outbuilding_ac"].watts - true_avg) < 0.25 * true_avg


def test_published_ac_power_tracks_truth() -> None:
    _levels, mean, _st = _result()
    # Before the fixes both central ACs were about 2 kW off on average.
    assert mean["east_hvac"] is not None and mean["east_hvac"] < 300.0
    assert mean["west_hvac"] is not None and mean["west_hvac"] < 300.0


def test_plug_metered_tvs_stay_measured_and_exact() -> None:
    _levels, mean, statuses = _result()
    for tv in TVS:
        assert statuses[tv] == {"measured"}
        assert mean[tv] is not None and mean[tv] < 2.0
