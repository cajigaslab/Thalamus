'''Jester 170830 loaders: memmapped neural data, trial table, channel map.

Data layout (Pesaran-lab nspike export, verified 2026-12-07):
  <root>/<rec>/rec<rec>.RM1_ECOG_4.lfp.dat   float32 uV, 214 ch interleaved, 1 kHz
  <root>/<rec>/rec<rec>.RM1_SC32_1.mu.dat    int16 counts, 32 ch interleaved, 30 kHz (native)
  <root>/mat/Trials.mat                      Trials struct array; event times in ms:
                                             StartOn from recording start, the rest
                                             (TargsOn, Go, ReachStart, TargAq, End)
                                             relative to StartOn.

Alignment was checked by the high-gamma envelope peaking at ReachStart (see --validate).

Usage:
  python -I -m neurosim.jester --validate [--rec 019]
'''
import os
import argparse

import numpy as np

DEFAULT_ROOT = os.path.expanduser('~/jester_170830')
CACHE_DIR = os.path.expanduser('~/neurosim_cache')
RECS = ('019', '020', '021')

N_ECOG = 214
N_SC32 = 32
FS_LFP = 1000
FS_RAW = 30000
REACH_TASKCODE = 9
EVENTS = ('TargsOn', 'Go', 'ReachStart', 'TargAq', 'End')


def channel_names(include_sc32=True):
  '''RHX-style names: ECoG -> A-000..A-127, B-000..B-085; SC32 -> C-000..C-031.'''
  names = ['A-%03d' % i for i in range(128)] + ['B-%03d' % i for i in range(N_ECOG - 128)]
  if include_sc32:
    names += ['C-%03d' % i for i in range(N_SC32)]
  return names


def ecog_lfp(rec, root=DEFAULT_ROOT):
  '''(n_samples, 214) float32 uV memmap at 1 kHz.'''
  path = os.path.join(root, rec, 'rec%s.RM1_ECOG_4.lfp.dat' % rec)
  return np.memmap(path, dtype='<f4', mode='r').reshape(-1, N_ECOG)


def sc32_mu(rec, root=DEFAULT_ROOT):
  '''(n_samples, 32) int16 memmap at 30 kHz.'''
  path = os.path.join(root, rec, 'rec%s.RM1_SC32_1.mu.dat' % rec)
  return np.memmap(path, dtype='<i2', mode='r').reshape(-1, N_SC32)


def load_trials(root=DEFAULT_ROOT, taskcode=REACH_TASKCODE):
  '''Trial table as a dict of numpy arrays. Event times are ABSOLUTE ms from rec start.

  Only successful trials of `taskcode` with a finite TargsOn are kept.
  '''
  import scipy.io as sio
  T = sio.loadmat(os.path.join(root, 'mat', 'Trials.mat'),
                  squeeze_me=True, struct_as_record=False)['Trials']
  rows = [t for t in T
          if t.TaskCode == taskcode and t.Success == 1 and np.isfinite(t.TargsOn)]
  out = {
      'rec': np.array([str(t.Rec) for t in rows]),
      'trial': np.array([int(t.Trial) for t in rows]),
      'target': np.array([int(t.Target) for t in rows]),
      'start_on': np.array([float(t.StartOn) for t in rows]),
  }
  for ev in EVENTS:
    out[ev] = out['start_on'] + np.array([float(getattr(t, ev)) for t in rows])
  return out


def subset(trials, mask):
  return {k: v[mask] for k, v in trials.items()}


def validate(rec, root):
  import scipy.signal as ss
  tr = load_trials(root)
  print('trials (TaskCode %d):' % REACH_TASKCODE, len(tr['rec']),
        {r: int((tr['rec'] == r).sum()) for r in RECS})
  print('targets:', dict(zip(*np.unique(tr['target'], return_counts=True))))
  t = subset(tr, tr['rec'] == rec)
  x = ecog_lfp(rec, root)
  print('rec %s ECoG: %s samples = %.1f s' % (rec, x.shape[0], x.shape[0] / FS_LFP))

  # Event alignment: trial-averaged log high-gamma envelope around each event.
  sos = ss.butter(4, [70, 150], 'bandpass', fs=FS_LFP, output='sos')
  lags = np.arange(-1000, 1000)
  curves = {}
  for ev in ('TargsOn', 'Go', 'ReachStart'):
    acc = np.zeros(len(lags))
    for c in t[ev].astype(int):
      seg = np.asarray(x[c - 1000:c + 1000], dtype=np.float64)
      acc += np.log(ss.sosfiltfilt(sos, seg, axis=0) ** 2 + 1e-6).mean(1)
    curves[ev] = np.convolve(acc / len(t[ev]), np.ones(50) / 50, 'same')
    peak = lags[100:-100][np.argmax(curves[ev][100:-100])]
    print('  %-10s mean-channel HG peak at %+5d ms' % (ev, peak))

  # Scaling: uV -> RHX counts (0.195 uV/bit, offset 32768). Report clipping.
  sample = np.asarray(x[::50])
  counts = 32768 + sample / 0.195
  clip = np.mean((counts < 0) | (counts > 65535))
  print('ECoG uV p0.01/p99.99: %.0f / %.0f  -> clipped fraction at 0.195 uV/bit: %.2e'
        % (np.percentile(sample, 0.01), np.percentile(sample, 99.99), clip))
  mu = np.asarray(sc32_mu(rec, root)[:FS_RAW * 60])
  print('SC32 mu.dat int16 std per ch (median): %.1f counts, range %d..%d'
        % (np.median(mu.std(0)), mu.min(), mu.max()))

  os.makedirs(CACHE_DIR, exist_ok=True)
  np.savez(os.path.join(CACHE_DIR, 'jester_trials.npz'), **tr)
  try:
    import matplotlib
    matplotlib.use('Agg')
    from matplotlib import pyplot as plt
    fig, ax = plt.subplots(figsize=(7, 3.5))
    for ev, cur in curves.items():
      ax.plot(lags, cur, label=ev)
    ax.axvline(0, color='k', lw=0.5)
    ax.set_xlabel('ms from event')
    ax.set_ylabel('log HG power (mean over 214 ch)')
    ax.set_title('rec %s event alignment (n=%d reach trials)' % (rec, len(t['rec'])))
    ax.legend()
    fig.tight_layout()
    out = os.path.join(CACHE_DIR, 'alignment_rec%s.png' % rec)
    fig.savefig(out, dpi=120)
    print('figure:', out)
  except ImportError:
    pass


if __name__ == '__main__':
  p = argparse.ArgumentParser()
  p.add_argument('--root', default=DEFAULT_ROOT)
  p.add_argument('--rec', default='019')
  p.add_argument('--validate', action='store_true')
  a = p.parse_args()
  if a.validate:
    validate(a.rec, a.root)
