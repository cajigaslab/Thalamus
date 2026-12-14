'''The ONE causal feature extractor, shared by offline training and the online decoder.

Training and serving must not diverge, so both call the same stateful objects on chunks:

  30 kHz stream --Decimator(30)--> 1 kHz --Features1k--> 10 ms ticks of [log HG power | LMP]
  1 kHz LFP file ------------------------> Features1k --> (same)

Ticks are anchored to ABSOLUTE 1 kHz sample indices (tick when idx % tick == tick-1), so an
offline run over a file and an online run over a replayed stream produce feature rows with
identical sample stamps. Those stamps are what scoring joins on.

All filters are causal IIR with carried state (sosfilt zi), so the chunk size doesn't matter:
running a file in one chunk or in 128-sample packets gives the same output (see selftest).
'''
import numpy as np
import scipy.signal as ss

FS = 1000
HG_BAND = (70.0, 150.0)
POWER_LP_HZ = 8.0     # smoothing of HG power, ~50 ms effective window
LMP_LP_HZ = 4.0
TICK = 10             # 1 kHz samples per feature tick (100 Hz feature clock)


class _SosState:
  '''sosfilt with per-channel state carried across calls.'''
  def __init__(self, sos, n_ch):
    self.sos = sos
    self.zi = None
    self.n_ch = n_ch

  def __call__(self, x):
    if self.zi is None:
      # Start at steady state for the first sample to avoid a big turn-on transient.
      zi1 = ss.sosfilt_zi(self.sos)                       # (n_sec, 2)
      self.zi = zi1[:, :, None] * x[0][None, None, :]     # (n_sec, 2, n_ch)
    y, self.zi = ss.sosfilt(self.sos, x, axis=0, zi=self.zi)
    return y


class Decimator:
  '''Causal anti-alias + pick every `factor`-th sample, anchored to absolute indices.

  Input sample with absolute index i (at fs_in) is kept iff i % factor == 0; it becomes
  1 kHz sample i // factor.
  '''
  def __init__(self, n_ch, fs_in=30000, factor=30, cutoff_hz=400.0, order=8):
    self.factor = factor
    self.lp = _SosState(ss.butter(order, cutoff_hz, 'lowpass', fs=fs_in, output='sos'), n_ch)

  def __call__(self, x, first_index):
    '''x: (n, ch) at fs_in, first sample has absolute index `first_index`.
    Returns (y, first_out_index): y (m, ch) at fs_in/factor.'''
    y = self.lp(np.asarray(x, dtype=np.float64))
    off = (-first_index) % self.factor
    keep = y[off::self.factor]
    return keep, (first_index + off) // self.factor


class Features1k:
  '''1 kHz signal -> feature ticks. Features per channel: log HG power, LMP.'''
  def __init__(self, n_ch):
    self.n_ch = n_ch
    self.hg = _SosState(ss.butter(4, HG_BAND, 'bandpass', fs=FS, output='sos'), n_ch)
    self.pw = _SosState(ss.butter(2, POWER_LP_HZ, 'lowpass', fs=FS, output='sos'), n_ch)
    self.lmp = _SosState(ss.butter(2, LMP_LP_HZ, 'lowpass', fs=FS, output='sos'), n_ch)
    self.dim = 2 * n_ch

  def __call__(self, x, first_index):
    '''x: (n, ch) at 1 kHz with absolute first index. Returns (tick_idx, feats (k, 2*ch)).

    tick_idx[j] is the absolute 1 kHz index of the sample the tick was taken at; the
    features use only samples <= tick_idx[j] (causal).'''
    x = np.asarray(x, dtype=np.float64)
    if len(x) == 0:
      return np.zeros(0, dtype=np.int64), np.zeros((0, self.dim))
    p = self.pw(self.hg(x) ** 2)
    l = self.lmp(x)
    idx = first_index + np.arange(len(x))
    sel = np.nonzero(idx % TICK == TICK - 1)[0]
    feats = np.concatenate([np.log(np.maximum(p[sel], 1e-3)), l[sel]], axis=1)
    return idx[sel], feats


def features_for_file(lfp, chunk=60_000):
  '''Run Features1k over a whole (n, ch) 1 kHz array. Returns (tick_idx, feats float32).'''
  fx = Features1k(lfp.shape[1])
  ti, fs = [], []
  for s in range(0, lfp.shape[0], chunk):
    t, f = fx(lfp[s:s + chunk], s)
    ti.append(t)
    fs.append(f.astype(np.float32))
  return np.concatenate(ti), np.concatenate(fs)


def stack_history(feats, tick_rows, n_hist, hist_step):
  '''Concatenate features at rows r, r-step, ..., r-(n_hist-1)*step -> (len(rows), n_hist*D).

  Rows that reach before 0 are clipped to row 0 (only matters in the first second).'''
  rows = np.asarray(tick_rows)[:, None] - hist_step * np.arange(n_hist)[None, :]
  rows = np.clip(rows, 0, len(feats) - 1)
  return feats[rows].reshape(len(tick_rows), -1)


def _selftest():
  rng = np.random.default_rng(0)
  x = rng.standard_normal((5000, 3)) * 50
  t_all, f_all = Features1k(3)(x, 0)
  fx = Features1k(3)
  parts = [fx(x[s:s + 37], s) for s in range(0, len(x), 37)]
  t_ch = np.concatenate([p[0] for p in parts])
  f_ch = np.concatenate([p[1] for p in parts])
  assert np.array_equal(t_all, t_ch)
  assert np.allclose(f_all, f_ch), np.abs(f_all - f_ch).max()
  dec = Decimator(3)
  y = rng.standard_normal((30 * 1000, 3))
  a, i0 = dec(y[:128 * 3 + 7], 1000)
  assert i0 * 30 >= 1000 and (i0 * 30) % 30 == 0
  print('features selftest ok: chunking-invariant, %d ticks' % len(t_all))


if __name__ == '__main__':
  _selftest()
