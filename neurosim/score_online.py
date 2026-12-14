'''Score the online decoder, and check online/offline parity.

  # 1) parity: fake_rhx source (30 kHz, 128-sample packets) -> OnlineClassifier
  #    vs offline features on the 1 kHz file -> same model. No Thalamus needed.
  python -m neurosim.score_online parity --rec 021 --start-s 300 --seconds 60

  # 2) score an online CSV written by target_decoder.py against ground truth
  python -m neurosim.score_online score --csv ~/neurosim_cache/online_021.csv --rec 021

  # 3) score velocity_decoder.py's CSV with the same metrics as the offline evaluation
  python -m neurosim.score_online velocity --csv ~/neurosim_cache/online_vel_021.csv --rec 021
'''
import os
import sys
import json
import argparse

import numpy as np

from . import jester
from .features import Features1k, TICK, stack_history
from .train_target_classifier import event_rows, softmax_logits

GRID = [('TargsOn', range(-200, 1001, 100)), ('ReachStart', range(-500, 501, 100))]


def parity(a):
  sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
  from target_decoder import OnlineClassifier
  from .fake_rhx import Source, BLOCK, UV_PER_BIT
  norm = np.load(a.model.replace('.npz', '_norm.npz'))
  mu, sd = norm['mu_%s' % a.rec], norm['sd_%s' % a.rec]
  m = np.load(a.model)
  src = Source(a.rec, a.root)
  cols = list(range(jester.N_ECOG))
  a0 = int(a.start_s * 30000) // 1920 * 1920
  n = int(a.seconds * 30000) // 1920 * 1920
  clf = OnlineClassifier(a.model, (mu, sd), jester.N_ECOG, 30000)
  on_t, on_p, comp = [], [], []
  import time
  for s in range(a0, a0 + n, 1920):
    counts = src.counts(s, 1920, cols).astype(float)
    for k in range(0, 1920, BLOCK):
      x = (counts[k:k + BLOCK] - 32768.0) * UV_PER_BIT
      t0 = time.perf_counter()
      for t, p in clf.step(x, s + k):
        on_t.append(t)
        on_p.append(p)
      comp.append((time.perf_counter() - t0) * 1e6)
  on_t, on_p = np.array(on_t), np.array(on_p)
  # Offline: same model on features from the 1 kHz file. Start the filters from the same
  # place as the online run so warm-up transients match.
  lfp = jester.ecog_lfp(a.rec, a.root)
  i0 = a0 // 30
  t_off, f_off = Features1k(jester.N_ECOG)(np.asarray(lfp[i0:i0 + n // 30]), i0)
  z = (f_off - mu) / sd
  common, io, ifo = np.intersect1d(on_t, t_off, return_indices=True)
  rows = ifo
  X = stack_history(z, rows, int(m['n_hist']), int(m['hist_step']))
  p_off = softmax_logits(X, m['W'], m['b'])
  p_on = on_p[io]
  skip = 200                                    # first 2 s: filter warm-up
  d = np.abs(p_on[skip:] - p_off[skip:])
  agree = np.mean(p_on[skip:].argmax(1) == p_off[skip:].argmax(1))
  c = np.array(comp)
  print('parity rec %s, %.0f s from %.0f s: %d ticks compared' % (a.rec, a.seconds, a.start_s, len(d)))
  print('  |P_online - P_offline|: median %.4f, p99 %.4f, max %.4f;  argmax agreement %.3f'
        % (np.median(d), np.percentile(d, 99), d.max(), agree))
  print('  online compute per 128-sample packet (214 ch): p50 %.0f us, p99 %.0f us, max %.0f us '
        '(budget 4267 us)' % (np.percentile(c, 50), np.percentile(c, 99), c.max()))
  return agree


def score(a):
  import csv
  rows = list(csv.reader(open(a.csv)))
  hdr, body = rows[0], rows[1:]
  tick = np.array([int(r[0]) for r in body])
  pnames = hdr[4:]
  classes = np.array([int(n[1:]) for n in pnames])
  P = np.array([[float(v) for v in r[4:]] for r in body])
  comp = np.array([float(r[3]) for r in body])
  tr = jester.load_trials(a.root)
  tr = jester.subset(tr, tr['rec'] == a.rec)
  order = np.argsort(tick)
  tick, P = tick[order], P[order]
  print('online CSV: %d ticks, src %.1f..%.1f s, %d trials in rec %s'
        % (len(tick), tick[0] / 1000, tick[-1] / 1000, len(tr['target']), a.rec))
  off = {}
  if a.offline and os.path.exists(a.offline):
    for r in json.load(open(a.offline))['sliding']:
      off[(r['event'], r['lag'])] = r.get('test_acc')
  out = []
  for ev, lags in GRID:
    for lag in lags:
      want = (event_rows(tr[ev], lag) + 1) * TICK - 1          # tick 1k index
      j = np.searchsorted(tick, want)
      ok = (j < len(tick)) & (tick[np.minimum(j, len(tick) - 1)] == want)
      if ok.sum() == 0:
        continue
      Pj, y = P[j[ok]], tr['target'][ok]
      acc = np.mean(classes[Pj.argmax(1)] == y)
      ll = -np.mean(np.log(np.maximum(Pj[np.arange(len(y)), np.searchsorted(classes, y)], 1e-12)))
      o = off.get((ev, lag))
      out.append({'event': ev, 'lag': lag, 'n': int(ok.sum()), 'acc': acc, 'll': ll, 'offline': o})
      print('  %-10s %+5d ms  n=%3d  online acc %.3f (ll %.2f)   offline %s'
            % (ev, lag, ok.sum(), acc, ll, '%.3f' % o if o is not None else '-'))
  print('compute us per packet: p50 %.0f p99 %.0f' % (np.percentile(comp, 50), np.percentile(comp, 99)))
  return out


def velocity(a):
  import csv
  from . import train_velocity_decoder as T
  vm = np.load(a.velocity_model)
  meta = json.loads(str(vm['meta']))
  ns = argparse.Namespace(root=a.root, profile=meta['profile'], lag_ms=meta['lag_ms'],
                          calib_s=meta['calib_s'], n_hist=int(vm['n_hist']), hist_step=int(vm['hist_step']))
  s = T.session(a.rec, jester.load_trials(a.root), ns)
  n = len(s['z'])
  p, v, have = np.zeros(n), np.zeros((n, 2)), np.zeros(n, dtype=bool)
  comp = []
  rows = list(csv.reader(open(a.csv)))[1:]
  for r in rows:
    k = (int(r[0]) + 1) // TICK - 1
    if 0 <= k < n:
      p[k], v[k], have[k] = float(r[4]), (float(r[5]), float(r[6])), True
    comp.append(float(r[3]))
  print('online velocity CSV: %d ticks covering %.1f%% of rec %s' % (len(rows), 100 * have.mean(), a.rec))
  print('[online]')
  on, _, _ = T.evaluate(None, s, ns, pv=(p, v))
  print('[offline, same model]')
  m = {k: vm[k] for k in ('gate_W', 'gate_b', 'vel_W', 'vel_b')}
  po, vo = T.predict(m, T.X_of(s, np.arange(n), ns))
  T.evaluate(None, s, ns, pv=(po, vo))
  sel = have.copy()
  sel[:200] = False
  print('per-tick |p_on - p_off| median %.4f; |v_on - v_off| median %.3f u/s; compute us p50/p99 %.0f/%.0f'
        % (np.median(np.abs(p[sel] - po[sel])), np.median(np.hypot(*(v[sel] - vo[sel]).T)),
           np.percentile(comp, 50), np.percentile(comp, 99)))


def main():
  p = argparse.ArgumentParser()
  p.add_argument('mode', choices=('parity', 'score', 'velocity'))
  p.add_argument('--velocity-model', default=os.path.join(jester.CACHE_DIR, 'velocity_model.npz'))
  p.add_argument('--root', default=jester.DEFAULT_ROOT)
  p.add_argument('--rec', default='021')
  p.add_argument('--model', default=os.path.join(jester.CACHE_DIR, 'target_model.npz'))
  p.add_argument('--start-s', type=float, default=300.0)
  p.add_argument('--seconds', type=float, default=60.0)
  p.add_argument('--csv')
  p.add_argument('--offline', default=os.path.join(jester.CACHE_DIR, 'target_model_results.json'))
  a = p.parse_args()
  {'parity': parity, 'score': score, 'velocity': velocity}[a.mode](a)


if __name__ == '__main__':
  main()
