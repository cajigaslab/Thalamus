# Jester continuous decoder: movement gate × velocity (2026-12-14)

The next step after the target classifier (`jester_replay_testbed.md`). Eevee's paradigm is
continuous cursor control, so the decoder has to output a **velocity** that a cursor can
integrate toward the intended target. It doesn't just name the target. There are two models:

1. **Movement gate:** P(moving) per 10 ms tick (move vs. not-move).
2. **Velocity model:** (vx, vy) during movement, giving speed and direction.

They combine as `v = P(move) · v̂` and drive the existing `Decoder` X/Y contract. The Rust
task in `cumulative`/`blend` mode integrates that velocity, with no Rust or C++ change.

## What the behavioral files contain (verified)

| File | Content | Use |
|---|---|---|
| `rec0XX.hnd.dat` | **Touchscreen position, 2 × uint16 (x, y) at 1 kHz**, same clock and length as the LFP. (0, 0) = no contact. | ✅ Start point, endpoint, and reach timing |
| `rec0XX.mocap.dat` | 2 × int16 at 30 kHz. ch0 = **120 Hz, 50 %-duty square wave** (motion-capture camera frame sync); ch1 = noise with sparse 3-sample spikes. | ❌ No kinematics |

- Read the touch data as **uint16**. Read as int16, x wraps around ±32768 and looks like
  garbage.
- **The trial events come from this signal.** `ReachStart` is lift-off from the center
  (median offset 0 ms) and `TargAq` is touch-down on the target (median −3 ms). So reach
  duration = `TargAq − ReachStart`, with a median of ~190 ms (p10–p90: 130–300 ms).
- The hand is off the screen during the reach, so **the in-air path is not recorded**.
  That's why the training paths below are synthetic.

### Workspace and target layout

Positions are measured relative to the center hold and scaled per axis so edge targets sit
at unit distance. The touch counts differ by axis: ~7,600 counts/unit in x and ~12,900 in y.
The 8-target layout is a **square ring**, numbered counter-clockwise from +x. It is
identical across all three sessions, with per-trial endpoint scatter of about 0.1 units:

| | T1 | T2 | T3 | T4 | T5 | T6 | T7 | T8 |
|---|---|---|---|---|---|---|---|---|
| nominal | (1,0) | (1,1) | (0,1) | (−1,1) | (−1,0) | (−1,−1) | (0,−1) never shown | (1,−1) |
| median reach | 150–180 ms | ~200 | ~150 | 175–200 | 185–205 | 230–300 | — | ~205 |

Corner targets take longer to reach, which fits their being farther away. Mean reach speed
is ~6 units/s. Which screen direction +y corresponds to isn't known from the data, and it
doesn't affect decoding.

## Training labels: synthetic straight reaches

Each trial's path is a straight line from that trial's own center to its own touch
endpoint, lasting its own measured duration. Reach duration is therefore the speed proxy.
There are two profiles:
- `linear`: constant velocity, `(end − start) / duration`;
- `minjerk`: minimum-jerk position `10τ³ − 15τ⁴ + 6τ⁵`, the classic bell-shaped reach speed
  (peak = 1.875 × mean).

`linear` decoded slightly better and is the default. Labels are on the same 10 ms tick grid
as the features. Code: `neurosim/kinematics.py`.

## Models (`neurosim/train_velocity_decoder.py`)

- **Features:** the same as the target classifier: causal log high-gamma + LMP on 214 ECoG
  channels, per-session z-score, and 6 history taps × 30 ms.
- **Gate:** PCA(60) → shrinkage LDA with equal priors.
  - Positives: lift-off → touch-down.
  - Negatives: center hold (TargsOn−300 ms → lift-off−100 ms) and target hold
    (touch-down+100 ms → End). Both are hard negatives: the hand is still, but planning or
    feedback is going on.
  - The inter-trial interval is excluded, because it has other, unlabeled hand movements.
- **Velocity:** PCA(60) → ridge (α = 10) on moving ticks, plus one speed-gain scalar
  calibrated on the training sessions (ridge shrinks speed ~2.3×).
- **Export:** plain numpy (`gate_W, gate_b, vel_W, vel_b`) in
  `~/neurosim_cache/velocity_model.npz`, the same convention as the target model.

## Offline results (train 019+020, held-out 021)

| | Train 019 | Train 020 | **Held-out 021** |
|---|---|---|---|
| Gate AUC (tick level) | 0.989 | 0.974 | **0.973** |
| Gate onset vs lift-off, p25/50/75 | −298/−105/−70 ms | −170/−80/−30 ms | **−100/−50/0 ms**, 1 % missed |
| Gate false alarms during center hold | 12.4 % of ticks | 8.8 % | **3.5 %** |
| Velocity correlation vx / vy (moving ticks) | 0.56 / 0.45 | 0.48 / 0.43 | **0.37 / 0.24** |
| Open-loop cursor: endpoint direction error (median) | 30° | 35° | **42°** |
| Cursor ends within 45° of the true direction | 65 % | 60 % | **55 %** |
| Cursor's nearest target is correct (chance 14 %) | 42 % | 34 % | **27 %** |
| Cursor length / true length (median) | 1.10 | 0.90 | **0.53** |

The open-loop cursor is built by integrating `P(move) · v̂` from lift-off − 300 ms to
touch-down + 300 ms for each trial, starting at the center. Figure:
`~/neurosim_cache/velocity_model_heldout.png`.

### What this says

1. **The movement gate is strong and early.** It fires a median of **50 ms before
   lift-off** on a session it has never seen, so it is predictive, not reactive. This is
   the most deployable piece: a "go" signal could start a cursor, or gate any other decoder.
2. **Direction is the weak link.** Held-out velocity correlation is 0.24–0.37, and the
   cursor lands in the right 45° wedge only about half the time. The plot also shows a
   **cross-session bias toward +x/+y**: many paths overshoot up and to the right.
3. **Directional information arrives late.** Sweeping the neural→kinematic lag
   (`--sweep` and the lag table below) puts the best velocity correlation at neural activity
   **lagging** movement by 100–150 ms (corr 0.58/0.41 at −100 ms). Assuming the brain leads
   (+50/+100 ms) makes it worse. The target classifier showed the same thing: it peaks
   ~300 ms after lift-off. In this dataset, with these features, direction signals look
   like movement execution or feedback, not planning. A closed-loop decoder can't use
   information that arrives after the movement it's supposed to produce.
4. **Speed doesn't transfer across sessions.** The gain calibrated to ~1.0 on the training
   sessions gives 0.53 on 021. Amplitude drift between sessions is real, so the task's
   speed scaling (or a per-session recalibration) will need tuning.
5. **Tried and dropped:** unsupervised bias removal (subtracting the mean gated velocity
   from the 300 s calibration block, valid because center-out targets are balanced). It
   didn't improve direction (41–46° error), so the limit is information, not offset.

| Neural vs kinematic lag | +50 | 0 | −50 | −100 | −150 | −200 | −300 ms |
|---|---|---|---|---|---|---|---|
| vx / vy corr (held-out) | .23/.22 | .37/.24 | .51/.30 | .58/.41 | .51/.52 | .29/.57 | .14/.63 |
| Cursor direction error | 60° | 42° | 48° | 52° | 42° | 46° | 57° |

(Negative lag = neural activity reflects movement that already happened.)

## Online: `velocity_decoder.py`

```bash
python -u velocity_decoder.py --norm-rec 021 --csv ~/neurosim_cache/online_vel_021.csv
python -m neurosim.score_online velocity --csv ~/neurosim_cache/online_vel_021.csv --rec 021
```

- **Inputs:** subscribes to INTAN through the shared `neurosim/online.py` (`OnlineFeatures`
  plus the `intan_ticks` loop, now also used by `target_decoder.py`).
- **Output:** injects `j = P(move) · v̂ / v_full` into `Decoder` X/Y at 100 Hz.
  - If |j| > 1, the vector is shrunk rather than clipped per axis, so direction survives
    saturation.
  - `--v-full` (default 8 u/s) is the speed that maps to full deflection. The Rust
    `cumulative` mode then integrates `c += j · S · dt` (S = `cumulative_speed`, 0.7).
- **Logging:** every tick is logged with its RHX sample, and `score_online velocity`
  rebuilds the same metrics from the live CSV and compares them with the offline model.

### Live replay (2026-12-14)

Full rec021 replay, 246 ch @ 30 kHz, through the real INTAN node. Three subscribers ran at
once: `velocity_decoder.py`, `target_decoder.py`, and `intan_soak_test.py` (all 246 ch,
covering the whole replay).

- **Online = offline, metric for metric.** The gate AUC (0.973), velocity correlation
  (0.36/0.24 vs 0.37/0.24), direction error (42°) and nearest-target accuracy (27 %) all
  match. Per tick, |ΔP(move)| has a median of 0.002. The target classifier rerun gave
  41.7 % vs 40.9 % offline at ReachStart +300 ms.
- **Compute per packet:** velocity decoder p50 0.47 ms, p99 0.96 ms; target decoder p50
  0.50 ms, p99 1.03 ms. The block budget is 4.27 ms.
- **Streaming was not clean with three subscribers. This is a real finding.**
  - The decoders saw 25 and 34 timestamp gaps. The soak lost ~1,440 packets (0.7 %, −254 ms
    of drift).
  - The loss is **episodic**: the first 0.6 s of the stream, one ~3 s episode at source
    t ≈ 128–131 s, and one isolated gap at 802 s. The rest was clean, and the server stayed
    on schedule throughout (worst send delay 17 ms).
  - Only 6 of the gaps were identical across the two decoders, so the INTAN node received
    the data and it was dropped **per subscriber**.
  - **Cause, in `src/grpc_impl.cpp` (analog RPC, ~lines 282–404):** each subscriber has a
    *single-slot* mailbox (`out_response`). Every INTAN block is swapped into it. If that
    client's writer hasn't sent the previous message yet (a client briefly behind, under CPU
    contention), the previous message is **silently overwritten**. That's fine for plots,
    but wrong for a decoder.
  - The 11-block drop from 2026-12-07 is almost certainly the same mechanism.
  - **Fixed later the same day:** a bounded per-subscriber queue. A 30 min, three-subscriber
    rerun had 0 gaps (next step 0).
  - The soak's 1 s gaps and 6 "bad shape" packets at startup are a different, harmless
    effect. The writer's 1 s `wait_for` timeout sends an *empty* `AnalogResponse` heartbeat
    while no data has arrived yet.

## Closing the loop: what's possible with replayed data

A replay can't respond to the cursor. Jester's brain never sees what the decoder does, so
"closing the loop" on recorded data means **driving a real cursor from the replayed
decoder output**, not closed-loop learning. That still tests everything except the brain:
- the injection contract;
- the task's integration and target logic in `cumulative`/`blend` mode;
- the Phase 0 safety gate under a live decoder;
- decoder→photon latency.

True closed-loop performance (the subject correcting errors via visual feedback, which is
how BMIs usually recover from imperfect open-loop accuracy) can only be measured with a live
subject.

## Next steps

0. **~~Fix silent per-client drops in the analog RPC.~~ Done 2026-12-14, gate passed.**
   - **Fix (`src/grpc_impl.cpp`, analog RPC):** the single-slot `out_response` mailbox is now
     a FIFO per subscriber. The writer thread drains the whole backlog on each wakeup.
     - The queue holds 1024 blocks (≈4.4 s at 30 kHz); `THALAMUS_ANALOG_QUEUE` overrides
       this. Only beyond that is the oldest block dropped.
     - Every drop is counted and logged as a warning (at most once a second).
     - Each subscriber's peak queue depth and total drops are logged as
       `analog stream '<node>' closed: max queue depth N, dropped M` in
       `~/thalamus_<start>.log`.
     - The 1 s empty heartbeat is unchanged. A failed `Write` now ends that subscription
       instead of being ignored.
   - **Soak tool:** `intan_soak_test.py` now counts exact gaps and lost samples from the RHX
     `timestamp` channel (subscribe with `--channels timestamp,...`). Its CLEAN verdict
     requires 0 gaps.
   - **Verification run:** rec020 replay, 246 ch @ 30 kHz, 30 min, with the same three
     concurrent subscribers as the run that lost 0.7 %. rec021 is only 893 s long, so rec020
     was used; this was a streaming test only.

     | Subscriber | Duration | Timestamp gaps | Core: dropped / max queue depth |
     |---|---|---|---|
     | `intan_soak_test.py` (timestamp + 246 ch) | 1,823 s, 427,416 packets | **0** (0 samples lost) | **0** / 105 blocks |
     | `target_decoder.py` (timestamp + 214 ch) | 1,795 s of source | **0** | **0** / 101 |
     | `velocity_decoder.py` (timestamp + 214 ch) | 1,795 s of source | **0** | **0** / 90 |

     - Each subscriber briefly fell up to ~100 blocks (~0.45 s) behind. The old single
       slot would have silently overwritten that backlog. The 1024-block queue leaves ~10×
       headroom.
     - Soak drift: one-time +545 ms step in the first ~10 s, then flat (±15 ms) for
       30 min. This is the soak catching up a startup backlog that is now delivered, not
       dropped. No queue built up.
     - The soak's "anomalies" (6.3 % of packets with inter-arrival > 12.8 ms) are RHX-style
       burst cadence (p99 inter-arrival 27.6 ms), not loss. The 6 bad-shape packets are the
       empty startup heartbeats.
     - Decoder compute stayed within budget: p50 ~0.5 ms, p99 0.9–1.4 ms.
   - **Still open:** a burst-delivered backlog means added *latency*, not loss. If a
     decoder routinely runs >100 ms behind, it should detect that from timestamps and skip
     ahead deliberately.
1. **Rig run, replay-driven cursor.** Run the eevee stack with a joystick task in
   `cumulative` mode and `joystick_node = "Decoder"`, fed by this replay. Check that the
   cursor heads toward the right target region, the safety gate behaves, and the photodiode
   gives decoder→photon latency. This needs the live rig config and an operator.
2. **Fuse the target classifier into velocity.** A first offline check is done (held-out
   021): `v = P(move) · Σ_k P(k)·target_k / 0.19 s` (0.19 s = median reach duration).
   - Nearest-target accuracy rose from **27 % to 34 %**. Direction error is unchanged (41°
     vs 42°), and paths are shorter (length ratio 0.33).
   - It's worth carrying as an `--direction classifier` option. It doesn't fix the late
     direction information.
3. **Earlier directional information.**
   - Try more spectral bands (beta desynchronization is a classic planning signal) and
     longer history.
   - Try the 32-channel SC32 microdrive at native 30 kHz (threshold crossings): intracortical
     units usually carry direction earlier than surface ECoG.
4. **Session drift.** Recalibrate speed gain per session, or use a short supervised
   calibration block (a few reaches per target), as a real BMI session would.
5. **Kalman / ReFIT-style decoder** once there is a live subject. ReFIT's
   intention-estimation retraining assumes closed-loop data, which only Eevee can provide.
