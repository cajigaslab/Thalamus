# Jester replay testbed: a stand-in live neural source + online target classifier (2026-12-07)

Before Eevee is implanted we need something that (a) pushes the closed-loop pipeline the way
live data will, at Eevee's scale, and (b) carries ground-truth behavior so we can measure
whether a decoder works. This testbed replays an old Pesaran-lab recording of **Jester doing
delayed center-out reaches (170830)** through the real INTAN node as if it were being recorded,
and runs a 7-way reach-target classifier on the stream.

```
~/jester_170830 (on disk)                       ground truth (Trials.mat)
   │ 214 ECoG (1 kHz LFP → 30 kHz)                    │
   │  + 32 SC32 (native 30 kHz)                       │
   ▼                                                  │
neurosim/fake_rhx.py  ── RHX TCP protocol ──▶ INTAN node (C++, unchanged)
   │  frame timestamp = source sample index           │ analog RPC, 246 ch @ 30 kHz
   │  trial events → Thalamus `log` RPC               ▼
   │                                        target_decoder.py
   │                                          decimate → features → model → softmax
   │                                                  │ inject P1..P6,P8 (100 Hz)
   │                                                  ▼
   │                                        "TargetDecoder" ANALOG node ──▶ STORAGE2
   └──────────────── neurosim/score_online.py joins by source sample ◀── online CSV
```

## The dataset (what is actually on disk)

| File | Content |
|---|---|
| `0XX/rec0XX.RM1_ECOG_4.lfp.dat` | **214 ch ECoG, float32 µV, 1 kHz** (rec019 1702.6 s, rec020 ~1893 s, rec021 892.8 s) |
| `0XX/rec0XX.RM1_SC32_1.mu.dat` | 32 ch SC32 microdrive, int16, **native 30 kHz** |
| `0XX/rec0XX.experiment.mat` | acquisition: 30 kHz, 256 ch streamed, drives RM1_ECOG_4 (214) + RM1_SC32_1 (32) |
| `mat/Trials.mat` | 841 trials; **TaskCode 9 = delayed reach: 677 trials**, targets {1–6, 8} (no 7), ~96 each |

- The raw 30 kHz broadband ECoG (`rec0XX.dat`, ~26 GB per recording on cortex) was **not**
  downloaded. ECoG is replayed as 1 kHz LFP upsampled to 30 kHz, so content above ~450 Hz is
  empty (`--noise-uv` adds an amplifier noise floor). High-gamma and LMP, the features used
  here, are intact.
- Event times are in ms. `StartOn` counts from the start of the recording; `TargsOn`/`Go`/
  `ReachStart`/`TargAq` count from `StartOn`. **Validated:** the trial-averaged high-gamma
  envelope peaks at ReachStart −2 ms and Go +365 ms, which matches the ~360 ms median RT.
  Median TargsOn→Go delay is ~570 ms.
- Scaling: ECoG spans ±2.5 mV (p0.01/p99.99), so `32768 + µV/0.195` never clips. SC32 counts
  are passed through as-is (std ~18 counts; true µV/bit unknown, see `--sc32-gain`).
- 214 + 32 = **246 channels @ 30 kHz**. That is Eevee's planned ~244-channel scale at the
  rig's current rate (the Phase 2 gate).

## Components (`neurosim/`, plus `target_decoder.py`)

| File | What it does |
|---|---|
| `neurosim/jester.py` | memmap loaders, trial table, RHX channel map (ECoG → `A-000..A-127`, `B-000..B-085`; SC32 → `C-000..C-031`), `--validate` |
| `neurosim/features.py` | **the one causal feature extractor**, shared offline/online: `Decimator` (30k→1k, anchored to absolute sample index) + `Features1k` (log HG 70–150 Hz power smoothed at 8 Hz, LMP <4 Hz, 10 ms ticks). Chunking-invariant (selftest). |
| `neurosim/train_target_classifier.py` | offline features → z-score (per session, first 300 s) → 5-tick × 50 ms history → PCA(60) → shrinkage LDA; exported as plain numpy `W, b` (no pickles; ggml-ready) |
| `neurosim/fake_rhx.py` | fake Intan RHX TCP server (cmd :5000, waveform :5001); `--cadence rhx` (64 ms / 15-block bursts like RHX) or `smooth`; `--selftest` |
| `neurosim/make_replay_config.py` | writes `configs/jester_replay.json` (INTAN @ 127.0.0.1 with 246 ch, `TargetDecoder`, STORAGE2). **eevee.json is never used.** |
| `neurosim/thalamus_ctl.py` | flip node state headlessly (`INTAN Connected/Running`, `Storage Running`) through `observable_bridge_write` on :50051 |
| `target_decoder.py` | online classifier → `TargetDecoder` P-channels; per-tick CSV with the source sample |
| `neurosim/score_online.py` | `parity` (online vs offline, no Thalamus) and `score` (online CSV vs ground truth) |

Derived files go in `~/neurosim_cache/` (features, model `.npz`, norms, results JSON, online CSVs).

**Key contract:** the fake server sets each RHX frame timestamp to the absolute 30 kHz sample
index in the source recording. The INTAN node exposes that as its `timestamp` channel, so
every online prediction joins exactly to ground-truth events. The real RHX also sends a
sample counter, so on Eevee the same field ties predictions to RHX-side recordings.

## How to run

```bash
# once
python -m neurosim.jester --validate --rec 019             # alignment figure + trial cache
python -m neurosim.train_target_classifier                  # train 019+020, test 021 → target_model.npz
python -m neurosim.make_replay_config                       # configs/jester_replay.json

# live replay (eevee stack must be DOWN: same ports 50050/50051)
python -m neurosim.fake_rhx --rec 021 --events localhost:50050 &
cp configs/jester_replay.json /tmp/replay_run.json           # the app rewrites its config on exit
python -m thalamus.task_controller --config /tmp/replay_run.json --no-orchestration &
python -m neurosim.thalamus_ctl INTAN Connected true
python -m neurosim.thalamus_ctl INTAN Running true
python -u target_decoder.py --norm-rec 021 --csv ~/neurosim_cache/online_021.csv
python -m neurosim.score_online score --csv ~/neurosim_cache/online_021.csv --rec 021
```

`--norm-rec` picks the per-session z-score stats (computed offline from that session's first
300 s, which stands in for a calibration block). A live session would compute them online
during a calibration period. That step is not built yet.

## Results

### Offline (train rec019+020 = 545 trials, held-out rec021 = 132 trials; chance 14.3%)

Time-resolved accuracy (a separate model per lag; 5-fold CV on train | held-out rec021):

| Event lag | −200 | 0 | +300 | +600 | +900 | +1000 (≈ movement) |
|---|---|---|---|---|---|---|
| TargsOn | .15 / .16 | .12 / .12 | .19 / .17 | .22 / .18 | .28 / .22 | .34 / .30 |

| Event lag | −300 | −100 | 0 | +100 | +200 | +300 | +400 |
|---|---|---|---|---|---|---|---|
| ReachStart | .21 / .23 | .26 / .19 | .33 / .20 | .44 / .36 | **.54 / .44** | **.54 / .46** | .53 / .34 |

- **Movement is decodable (~45–54%, 3–4× chance); delay-period planning barely is (~20%).**
  Delay information in surface ECoG is weak with these features. This is the main thing a
  better model or features (D6) has to improve.
- The online "sliding" model is one model for all times. Trained on pooled windows from
  ReachStart −100 to +400 ms, it reaches **41% on held-out rec021 at ReachStart +300 ms
  (log-loss 1.46 vs 1.95 uniform)** and stays near-uniform before movement. Training it on
  the whole TargsOn→movement span instead diluted it (≤26%).

### Online/offline parity (no Thalamus; `score_online parity`, rec021 300–360 s)
- The same samples go through fake_rhx (30 kHz, 128-sample packets) → `OnlineClassifier`,
  and through the 1 kHz file → offline pipeline.
- |ΔP| median 0.002, p99 0.013; argmax agrees on 96% of ticks (the disagreements are near-ties).
- Upsampler fidelity: |upsampled − LFP| at grid points ≈ 0.1 µV median against a ~50 µV signal.
- Online compute per packet (214 ch): **p50 0.39 ms, p99 0.53 ms** against the 4.27 ms block.

### Fake RHX alone (246 ch, 20 s, protocol-level client)
- Source/wall ratio 1.000, **0 timestamp gaps in 4,696 blocks**.
- `rhx` cadence reproduces the 64 ms bursts; `smooth` cadence gives one block per 4.2 ms
  (p99 5.2 ms).
- Generating a 64 ms group takes ~16 ms of CPU at 246 ch. It runs in a prefetch thread so
  sends stay on schedule.

### Live: fake RHX → real INTAN node → Thalamus → decoder (rec021, full replay)
Run on 2026-12-07 with a headless stack (`QT_QPA_PLATFORM=offscreen`) and `rhx` cadence.
Two analog subscribers ran at once: `target_decoder.py` (214 ECoG + timestamp) and
`intan_soak_test.py` (all 246 channels).

- **The unchanged INTAN node connected to the fake server**, parsed
  `Return: SampleRateHertz 30000`, and streamed 246 channels.
- **Soak, 246 ch @ 30 kHz, 840 s:** 196,862 packets (expected ≈196,866).
  - Final drift −7.4 ms, which equals the 8.4 ms fs-rounding artifact (see Caveats), so
    net drift is ≈ 0. No queue build-up.
  - 0 NaN, 0 bad shape. Gap p50/p99/max 2.6/28/33 ms: that's the 64 ms burst cadence (the
    soak's 6.4% "anomalies" are this cadence, not loss).
- **Decoder, full rec021:**
  - Online accuracy **matches offline at every lag** (n = 131 trials, chance 14.3%):
    ReachStart +200 ms 36.6% (offline 36.4%), **+300 ms 41.2% (offline 40.9%, log-loss
    1.46)**, +400 ms 31.3% (offline 29.5%). Pre-movement lags stay at chance in both.
  - Compute per packet (214 ch, including protobuf unpacking): p50 0.46–0.49 ms,
    p99 1.1–1.4 ms, max 3.5 ms. That's inside the 4.27 ms block, but the tail is closer
    than the parity bench suggested.
- **Open finding: two timestamp discontinuities at source t ≈ 857.5 s**
  (25724415→25725696, then 25725823→25725952). That is 11 blocks (~47 ms) missing out of
  ~209k.
  - The server's sends were contiguous and on schedule (send-late p99 1.2 ms), so the loss
    happened downstream: in the INTAN node or in the analog RPC to the decoder.
  - The soak had stopped at 840 s, so it can't say which. The decoder detected the gaps from
    the timestamp channel and reset its filters.
  - Next step: rerun with the soak covering the whole replay (and with
    `--cadence smooth`), and see whether the soak sees the same hole. If it does, the
    INTAN node dropped the blocks; if not, the decoder's subscription did.

## Caveats and gotchas
- **Thalamus reports fs = 30000.3 Hz.** `intan_node.cpp` stores the sample interval as
  integer ns (33,333 ns). Any drift/shortfall computed from `sample_intervals` therefore
  gains a ~1e-5 relative term (~8 ms over 14 min) that is not loss. Real RHX is affected the
  same way. Judge continuity by the RHX timestamp channel instead (exact).
- The fake server reads 8 ms ahead of "now" to cancel the interpolation filter delay, so
  timestamps equal true source time. A live source can't do that; the decoder's own causal
  delays (decimator, smoothing) are real and are not hidden.
- The INTAN node ignores `Connected`/`Running` in a config at load time. Flip them at runtime
  (UI or `neurosim.thalamus_ctl`).
- Each Python analog subscriber at 246 ch uses ~60–70% of a core, mostly protobuf decoding.
  It's fine today, and it's another argument for moving the decoder native (ggml plan).

## Next (not in this pass)
- A real-time calibration block (online z-score stats) instead of `--norm-rec`.
- Better models: delay-period information (more history, spectral bands, CCA/LSTM). Package
  Jester as `temporaldata`/`brainsets` for torch_brain (POYO-style) training offline.
- Drive the Rust task from the classifier (target selection, or probabilities → a cursor
  vector through `Decoder` X/Y), and measure closed-loop photon latency.
- Fetch one raw 30 kHz `rec0XX.dat` from cortex for broadband/spike-band realism.
