# Closed-loop BMI readiness: what the Jester replay testbed confirmed, and what's next

*Summary as of 2026-12-14. Technical detail and raw numbers: `jester_replay_testbed.md`
(target classifier, streaming) and `jester_velocity_decoder.md` (movement gate × velocity).
Program-wide status: `closed_loop_bci_status.md`.*

> **Update 2026-12-14 (afternoon):**
> - A continuous **movement gate × velocity decoder** is built and verified live through the
>   replay; online matches offline metric for metric. The gate is strong and predictive
>   (held-out AUC 0.97, fires a median 50 ms *before* lift-off). Direction is weak (median
>   42° error, 27 % nearest target vs 14 % chance) and its information arrives *after*
>   movement in this dataset.
> - The "one unexplained drop" below is now **explained**. The analog RPC keeps a
>   single-slot mailbox per subscriber, so a client that falls briefly behind loses blocks
>   silently. With three subscribers this cost 0.7 % of packets in short episodes.
> - **Fixed the same day (A0 done):** the mailbox is now a bounded per-subscriber queue with
>   a drop counter. A 30 min, 246 ch @ 30 kHz replay with three concurrent subscribers showed
>   **0 timestamp gaps in every subscriber and 0 drops in the core** (peak backlog ~100
>   blocks ≈ 0.45 s, against a 1024-block limit). This clears the software half of the
>   Phase 2 "zero drops" gate. Details: `jester_velocity_decoder.md`, next step 0.

## In one paragraph

Before Eevee is implanted we can't test the closed-loop pipeline on live neural data, so we
built a stand-in. An old recording of Jester doing delayed center-out reaches (214-channel
ECoG + 32-channel microdrive, 170830) is replayed through a fake Intan RHX server into our
**unchanged** INTAN node, at Eevee's planned scale (**246 channels @ 30 kHz**). An online
classifier then predicts the reach target in real time. Because the replay carries ground-truth
behavior, we can score the decoder exactly as it runs. The full run showed:
- the ingest path holds at Eevee scale (≈0 net drift over 14 minutes);
- the online decoder reproduces its offline accuracy (**41.2% live vs 40.9% offline**, chance 14%);
- inference fits inside the 4.27 ms data block.

It also surfaced one unexplained loss: 11 blocks (~47 ms) dropped once. Most of the software
path from electrode data to decoded output has now been run end to end at full scale; until
today it existed only in pieces.

## What the testbed is

```
recorded Jester data ──▶ fake RHX server ──TCP──▶ INTAN node ──gRPC──▶ target_decoder.py
 (ground truth known)     (same protocol as          (C++, unchanged)    features → model →
                           the real Intan box)                           P(target), 100 Hz
                                                                              │
              score_online.py ◀── joins predictions to true trial events ◀───┘
                                   by the RHX sample counter
```

Everything downstream of the TCP socket is the production code path. Only the source of the
bytes is fake.

## What we confirmed, and why it matters on implant day

| # | Confirmed | Evidence | Why it matters for Eevee |
|---|---|---|---|
| 1 | **The ingest path carries Eevee-scale data.** | 246 ch @ 30 kHz for 840 s: 196,862 packets (≈all expected), net drift ≈0, 0 NaN / malformed packets. | This is the software half of the Phase 2 gate (~244 ch, no drops). The open risk shrinks to the hardware side (RHX software, USB, headstages), which a real-Intan soak can isolate. |
| 2 | **Predictions can be tied exactly to behavior.** | Every decoder output is stamped with the RHX sample counter and joined to trial events with no clock alignment. | The real RHX sends the same counter. On Eevee, every online prediction lines up exactly with the RHX recording and task events, for scoring, debugging and recalibration. |
| 3 | **Offline training transfers to online use unchanged (train/serve parity).** | One shared causal feature extractor. Online/offline probabilities differ by a median of 0.002. Live accuracy matches offline at every time lag (41.2% vs 40.9% at reach +300 ms). | This is the workflow Eevee needs: record sessions → train offline → deploy online, with a guarantee that the deployed model behaves as validated. A common silent failure of BMI pipelines is ruled out. |
| 4 | **Inference fits the real-time budget at 214 channels.** | Per packet: median ~0.5 ms, p99 1.1–1.4 ms, max 3.5 ms, against a 4.27 ms block. | Headroom exists today in Python. The tail is tighter than the bench suggested, and Python unpacking of 246-channel packets costs ~60–70% of a core per subscriber. This supports the planned ggml/native move once models grow. |
| 5 | **Decoders can publish without C++/Rust changes.** | P(target) is injected into a `TargetDecoder` node, the same pattern as the existing `Decoder` X/Y node that the Rust task already consumes. | Swapping decoders, or adding a new output type, is a Python-side change. The rendering/task side stays untouched and validated. |
| 6 | **Real primate ECoG is decodable with this pipeline, with a clear limit.** | Cross-session (train 019+020 → test 021): 44–46% during movement (3× chance). The delay/planning period sits near chance (~20%). | It sets a realistic baseline and benchmark. It warns that planning-period decoding needs better features or models, and that **continuous movement decoding is the stronger signal**. That is good news, because Eevee's task is continuous cursor control. |
| 7 | **The stack can run headless and scripted.** | Offscreen Thalamus; INTAN/Storage controlled through `neurosim/thalamus_ctl.py`; selftests for features and the RHX protocol. | Benches become repeatable and automatable: regression tests on every pipeline change, fault injection, and overnight soaks, without an operator. |

## What it does *not* prove (honest limits)

- **No Intan hardware in the loop.** USB, headstages, RHX's own buffering and real noise are
  untested at 244 ch. The bench removes them on purpose.
- **No real 30 kHz broadband ECoG.** The ECoG is 1 kHz LFP upsampled, so there is no
  spike-band content or realistic noise floor. The raw `rec0XX.dat` (~26 GB/rec) is on
  cortex if needed.
- **Not truly closed-loop.** The replay can't respond to what the decoder does. It validates
  plumbing, timing, parity and accuracy, but not learning, adaptation or feedback control.
- **Jester ≠ Eevee.** Different array, cortical coverage and task (reach to 7 targets vs
  joystick cursor). Expect accuracies to change.
- **Calibration was borrowed offline.** Session normalization came from an offline pass, not
  a live calibration block.
- **~~One unexplained drop.~~ Fixed 2026-12-14 (A0).** 11 blocks (~47 ms) went missing downstream of the server at
  ~857 s. It was detected and handled (filter reset), but its cause is unknown.
- **No photons yet.** Classifier output never reached the subject display, so
  decoder→screen latency with this pipeline is unmeasured.

## Where we stand on the path to closed loop

| Stage | Status |
|---|---|
| Neural data in (Intan → Thalamus) | ✅ bench at full scale · ⬜ real hardware at 244 ch |
| Feature extraction (causal, shared offline/online) | ✅ |
| Model, offline train → online deploy | ✅ baseline classifier · ✅ movement gate + velocity (synthetic straight-path labels), live-verified · 🟡 direction accuracy |
| Decoder → task contract (`Decoder` X/Y, `TargetDecoder`) | ✅ (X/Y verified live in July with the PoC decoder) |
| Task + rendering (Rust executor, direct/cumulative/blend) | ✅ in production |
| Latency, photodiode | ✅ render floor 10.4 ms · ⬜ true decoder→photon |
| Safety (Phase 0) | 🟡 NaN/stale/abort done · ⬜ kill-switch, fault-injection bench |
| Calibration / recalibration workflow | ⬜ |

## Next steps

Ordered roughly by dependency. Each has a concrete "done when".

### A. Close out the bench (no animal, ~days each)

0. **~~Lossless analog delivery to decoders.~~ Done 2026-12-14.** The single-slot
   `out_response` mailbox in `grpc_impl.cpp` is now a bounded per-subscriber queue (1024
   blocks) with a logged drop counter. A three-subscriber 30 min replay (246 ch @ 30 kHz)
   showed 0 timestamp gaps and 0 core drops.
1. **~~Explain the 11-block drop.~~ Explained:** silent per-client mailbox overwrite (see A0).
   Fixed by A0. `intan_soak_test.py` now counts exact timestamp gaps.
   - Remaining: repeat the 30 min run in `smooth` cadence (the A0 run used `rhx`), so there
     are two consecutive clean runs.
2. **Live calibration block.**
   - The decoder computes its normalization during the first N seconds of a session, then
     freezes it; this replaces `--norm-rec`.
   - *Done when:* a live replay with online calibration matches today's accuracy.
3. **Fault-injection bench for Phase 0, using the fake server as the fault source.**
   - Add `fake_rhx` modes for stall, dropped blocks, rail/garbage values and disconnect.
     Verify the Rust task fails safe in 100% of cases.
   - Build the operator kill-switch (force `joystick_node` back to `Joystick` without a
     restart).
   - *Done when:* the Phase 0 gate in `closed_loop_bci_status.md` can be ticked.
4. **Replay-in-the-loop on the rig, with photons.**
   - Map decoder output into the running joystick task through `Decoder` X/Y, and drive the
     photodiode square from it.
   - *Done when:* true decoder→photon latency is measured (status item 8, which also
     reconciles the 11 vs 27 ms numbers).

### B. Make the model track match Eevee's task (in parallel with A)

5. **Continuous decoding, not just classification: first version done.**
   - `hnd.dat` is touch position (uint16 at 1 kHz), from which the trial events are
     derived. `mocap.dat` is only a 120 Hz camera sync, with no kinematics.
   - The gate × velocity decoder is trained on synthetic straight paths whose speed comes
     from reach duration (`jester_velocity_decoder.md`).
   - Original plan, kept for reference:
   - Eevee's paradigm is cursor control, and Jester's movement-period signal is the strong
     one. Check whether `rec0XX.hnd.dat` / `mocap.dat` hold usable hand kinematics (likely,
     not yet inspected).
   - If they do, train a velocity decoder (Kalman / ridge on the same features) and replay it
     through `Decoder` X/Y.
   - *Done when:* the decoded velocity correlates with true hand velocity on held-out data,
     and drives the cursor in replay.
6. **Better models for planning-period information.**
   - Spectral bands beyond high gamma, longer history, and nonlinear/sequence models.
   - Package Jester as `temporaldata`/`brainsets` for torch_brain (POYO-style)
     cross-session training. Today's numbers are the baseline to beat.
7. **Native inference when a model is chosen.**
   - Export to ggml (the model is already plain matrices), and move protobuf unpacking out
     of Python.
   - *Done when:* p99 compute is well under 1 ms at 244 ch.

### C. Hardware and implant readiness (needs the real Intan setup)

8. **Real-RHX Phase 2 soak:** ≥244 channels through the actual Intan box and headstages, at
   the rate we'll use (30 kHz), ≥30 min, zero gaps by RHX timestamp. Compare against the
   bench to attribute any loss.
9. **Eevee's array in the config:** channel map/naming for the real implant, so
   `make_replay_config` and the decoder use Eevee's layout from day one.
10. **Day-1 protocol, written down before implant.** This testbed already rehearses each
    step:
    1. Record open-loop joystick sessions.
    2. Train offline with the same pipeline.
    3. **Shadow mode:** the decoder runs live and logs, but doesn't control; it is scored
       exactly as here.
    4. Shared control via `blend`.
    5. Full decoder control, with the kill-switch armed.

## Bottom line

The software path from raw Intan bytes to a decoded output, at Eevee's channel count and
sample rate, has now run end to end. It is scored against ground truth, has offline/online
parity, and fits the real-time budget. Remaining risk is concentrated in a few named places:
- ~~one unexplained drop~~ (explained and fixed 2026-12-14; see A0);
- the real Intan hardware leg;
- Phase 0 safety items;
- a continuous decoder suited to Eevee's task;
- the decoder→photon measurement.

Each now has a bench to test it, and most can be closed before implant.
