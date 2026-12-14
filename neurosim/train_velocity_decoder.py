'''Two-stage continuous decoder for Jester reaches: movement gate x velocity model.

Labels come from neurosim.kinematics: synthetic straight-line paths from each trial's center to
its touch endpoint over its true reach duration (lift-off -> touch-down), 'minjerk' or 'linear'.

  gate      P(moving) per 10 ms tick. Positives: lift-off..touch-down. Negatives: center hold
            (TargsOn-300 .. lift-off-100) and target hold (touch-down+100 .. End). The ITI is
            excluded from training (other, unlabeled hand movements happen there).
  velocity  ridge regression -> (vx, vy) in workspace units/s, trained on moving ticks.
  output    v = P(move) * v_hat  (soft gating), integrated by the task (cumulative) or here.

Evaluation on the held-out session (default 021):
  * gate: tick AUC, onset latency vs lift-off, false-alarm rate during the center hold
  * velocity: per-axis correlation on moving ticks; per-reach direction error
  * open-loop cursor: integrate v from lift-off-300 ms to touch-down+300 ms per trial, then
    score endpoint direction, nearest-target accuracy and distance to the true endpoint

Model exported as plain numpy (same convention as target_model.npz):
  gate_W (D,), gate_b, vel_W (D, 2), vel_b (2,), n_hist, hist_step, tick, meta

  python -m neurosim.train_velocity_decoder [--profile linear] [--lag-ms 0] [--sweep]
'''
import os
import json
import argparse

import numpy as np
from sklearn.decomposition import PCA
from sklearn.discriminant_analysis import LinearDiscriminantAnalysis
from sklearn.linear_model import Ridge
from sklearn.metrics import roc_auc_score

from . import jester, kinematics
from .features import stack_history, TICK
from .train_target_classifier import rec_features, session_norm, event_rows

CACHE = jester.CACHE_DIR
NOMINAL = {k: np.array(v, float) for k, v in kinematics.TARGETS.items()}


def session(rec, trials, args):
  ti, f = rec_features(rec, args.root)
  mu, sd = session_norm(f, int(args.calib_s * 1000 / TICK))
  z = ((f - mu) / sd).astype(np.float32)
  g = kinematics.reach_geometry(rec, trials, args.root)
  pos, vel, moving, trial_of = kinematics.tick_kinematics(g, len(z), args.profile, args.lag_ms)
  t = g['trials']
  gate_lab = np.full(len(z), -1)                       # -1 = unused
  for i in np.nonzero(g['ok'])[0]:
    a = event_rows(t['TargsOn'][i:i + 1], -300)[0]
    b = event_rows(g['start_ms'][i:i + 1], -100)[0]
    gate_lab[a:b] = 0
    c = event_rows(g['end_ms'][i:i + 1], 100)[0]
    d = event_rows(t['End'][i:i + 1], 0)[0]
    gate_lab[c:d] = 0
  gate_lab[moving] = 1
  return {'rec': rec, 'z': z, 'mu': mu, 'sd': sd, 'geom': g, 'vel': vel, 'moving': moving,
          'gate_lab': gate_lab, 'trial_of': trial_of}


def X_of(s, rows, a):
  return stack_history(s['z'], rows, a.n_hist, a.hist_step)


def fit(train, a):
  rows_g = [np.nonzero(s['gate_lab'] >= 0)[0] for s in train]
  Xg = np.concatenate([X_of(s, r, a) for s, r in zip(train, rows_g)])
  yg = np.concatenate([s['gate_lab'][r] for s, r in zip(train, rows_g)])
  pca = PCA(a.n_pca, random_state=0).fit(Xg)
  lda = LinearDiscriminantAnalysis(solver='lsqr', shrinkage='auto', priors=[0.5, 0.5]).fit(pca.transform(Xg), yg)
  rows_v = [np.nonzero(s['moving'])[0] for s in train]
  Xv = np.concatenate([X_of(s, r, a) for s, r in zip(train, rows_v)])
  yv = np.concatenate([s['vel'][r] for s, r in zip(train, rows_v)])
  ridge = Ridge(alpha=a.alpha).fit(pca.transform(Xv), yv)
  # Fold PCA into linear readouts. LDA binary: logit = x @ coef + intercept.
  P = pca.components_.T
  gate_W = P @ lda.coef_[0]
  gate_b = float(lda.intercept_[0] - pca.mean_ @ gate_W)
  vel_W = P @ ridge.coef_.T
  vel_b = ridge.intercept_ - pca.mean_ @ vel_W
  return {'gate_W': gate_W, 'gate_b': gate_b, 'vel_W': vel_W, 'vel_b': vel_b,
          'n_gate': len(yg), 'n_vel': len(yv)}


def predict(m, X):
  p = 1.0 / (1.0 + np.exp(-(X @ m['gate_W'] + m['gate_b'])))
  v = X @ m['vel_W'] + m['vel_b']
  return p, v


def evaluate(m, s, a, verbose=True, pv=None):
  '''Metrics on session s. pv=(p, v) per tick to score precomputed (e.g. online) predictions.'''
  if pv is None:
    p, v = predict(m, X_of(s, np.arange(len(s['z'])), a))
  else:
    p, v = pv
  out = {}
  lab = s['gate_lab']
  use = lab >= 0
  out['gate_auc'] = float(roc_auc_score(lab[use], p[use]))
  g, t = s['geom'], s['geom']['trials']
  # onset latency: first tick with p>0.5 in [lift-off-500, touch-down+300]
  lat, fa = [], []
  for i in np.nonzero(g['ok'])[0]:
    r0 = event_rows(g['start_ms'][i:i + 1], -500)[0]
    r1 = event_rows(g['end_ms'][i:i + 1], 300)[0]
    rl = event_rows(g['start_ms'][i:i + 1], 0)[0]
    hit = np.nonzero(p[r0:r1] > 0.5)[0]
    lat.append((r0 + hit[0] - rl) * TICK if len(hit) else np.nan)
    h0 = event_rows(t['TargsOn'][i:i + 1], -300)[0]
    fa.append(np.mean(p[h0:rl - 10] > 0.5))
  lat = np.array(lat)
  out['onset_ms_p25_50_75'] = np.nanpercentile(lat, [25, 50, 75]).tolist()
  out['onset_missed'] = float(np.isnan(lat).mean())
  out['hold_false_alarm_frac'] = float(np.mean(fa))
  mv = s['moving']
  out['vel_corr'] = [float(np.corrcoef(v[mv, k], s['vel'][mv, k])[0, 1]) for k in range(2)]
  # per-reach direction from mean decoded velocity while moving
  ang_err, end_err, nearest_ok, gain, end_ang = [], [], [], [], []
  targets = sorted(NOMINAL)
  shown = [k for k in targets if k != 7]
  for i in np.nonzero(g['ok'])[0]:
    rows = np.nonzero(s['trial_of'] == i)[0]
    rows = rows[mv[rows]]
    true = g['end_xy'][i]
    if len(rows):
      md = v[rows].mean(0)
      ang_err.append(np.degrees(np.abs(np.angle(np.exp(1j * (np.arctan2(md[1], md[0]) - np.arctan2(true[1], true[0])))))))
    r0 = event_rows(g['start_ms'][i:i + 1], -300)[0]
    r1 = event_rows(g['end_ms'][i:i + 1], 300)[0]
    cur = (p[r0:r1, None] * v[r0:r1]).sum(0) * TICK / 1000.0
    end_err.append(np.hypot(*(cur - true)))
    gain.append(np.hypot(*cur) / np.hypot(*true))
    # nearest shown target by direction (cursor distance scale may be off; direction is the test)
    ang = np.arctan2(cur[1], cur[0])
    d = [abs(np.angle(np.exp(1j * (ang - np.arctan2(*NOMINAL[k][::-1]))))) for k in shown]
    nearest_ok.append(shown[int(np.argmin(d))] == g['target'][i])
    end_ang.append(np.degrees(abs(np.angle(np.exp(1j * (ang - np.arctan2(true[1], true[0])))))))
  out['dir_err_deg_median'] = float(np.median(ang_err))
  out['cursor_dir_err_deg_median'] = float(np.median(end_ang))
  out['cursor_nearest_target_acc'] = float(np.mean(nearest_ok))
  out['cursor_within_45deg'] = float(np.mean(np.array(end_ang) < 45))
  out['cursor_gain_median'] = float(np.median(gain))
  out['cursor_end_err_median'] = float(np.median(end_err))
  if verbose:
    print('  gate: AUC %.3f | onset vs lift-off ms p25/50/75 %s, missed %.0f%% | center-hold false alarm %.1f%% of ticks'
          % (out['gate_auc'], np.round(out['onset_ms_p25_50_75']).astype(int).tolist(),
             100 * out['onset_missed'], 100 * out['hold_false_alarm_frac']))
    print('  velocity: corr vx %.2f vy %.2f (moving ticks) | per-reach mean-direction error median %.0f deg'
          % (*out['vel_corr'], out['dir_err_deg_median']))
    print('  open-loop cursor: endpoint direction error median %.0f deg, within 45 deg %.0f%%, '
          'nearest-target %.0f%% (chance 14%%), |cursor|/|true| median %.2f'
          % (out['cursor_dir_err_deg_median'], 100 * out['cursor_within_45deg'],
             100 * out['cursor_nearest_target_acc'], out['cursor_gain_median']))
  return out, p, v


def main():
  ap = argparse.ArgumentParser()
  ap.add_argument('--root', default=jester.DEFAULT_ROOT)
  ap.add_argument('--train', nargs='+', default=['019', '020'])
  ap.add_argument('--test', default='021')
  ap.add_argument('--profile', choices=('minjerk', 'linear'), default='linear')
  ap.add_argument('--lag-ms', type=int, default=0, help='kinematics shifted later by this (neural lead)')
  ap.add_argument('--n-pca', type=int, default=60)
  ap.add_argument('--n-hist', type=int, default=6)
  ap.add_argument('--hist-step', type=int, default=3)
  ap.add_argument('--alpha', type=float, default=10.0)
  ap.add_argument('--calib-s', type=float, default=300.0)
  ap.add_argument('--sweep', action='store_true', help='compare profiles / lags / history')
  ap.add_argument('--out', default=os.path.join(CACHE, 'velocity_model.npz'))
  a = ap.parse_args()
  trials = jester.load_trials(a.root)

  if a.sweep:
    configs = [dict(profile=p, lag_ms=l, n_hist=nh, hist_step=hs)
               for p in ('minjerk', 'linear') for l in (0, 100)
               for nh, hs in ((5, 5), (6, 3))]
    rows = []
    for c in configs:
      for k, v in c.items():
        setattr(a, k, v)
      train = [session(r, trials, a) for r in a.train]
      test = session(a.test, trials, a)
      m = fit(train, a)
      print('\n[%s lag %d hist %dx%d]' % (a.profile, a.lag_ms, a.n_hist, a.hist_step * TICK))
      res, _, _ = evaluate(m, test, a)
      rows.append((c, res))
    print('\nsummary (held-out %s):' % a.test)
    for c, r in rows:
      print('  %-8s lag %3d hist %dx%dms  AUC %.3f  corr %.2f/%.2f  cursor dir err %3.0f deg  nearest %.0f%%'
            % (c['profile'], c['lag_ms'], c['n_hist'], c['hist_step'] * TICK, r['gate_auc'],
               *r['vel_corr'], r['cursor_dir_err_deg_median'], 100 * r['cursor_nearest_target_acc']))
    return

  train = [session(r, trials, a) for r in a.train]
  test = session(a.test, trials, a)
  m = fit(train, a)
  print('trained gate on %d ticks, velocity on %d moving ticks (%s profile, lag %d ms)'
        % (m['n_gate'], m['n_vel'], a.profile, a.lag_ms))
  # Ridge shrinks speed; calibrate one scalar gain on the TRAIN sessions so open-loop cursor
  # excursions match the true reach length (direction is unaffected).
  g = np.median([evaluate(m, s, a, verbose=False)[0]['cursor_gain_median'] for s in train])
  m['vel_W'] = m['vel_W'] / g
  m['vel_b'] = m['vel_b'] / g
  print('speed gain calibration (train): x%.2f' % (1 / g))
  for s in train:
    print('[train %s]' % s['rec'])
    evaluate(m, s, a)
  print('[held-out %s]' % a.test)
  res, p, v = evaluate(m, test, a)
  meta = {'train': a.train, 'test': a.test, 'profile': a.profile, 'lag_ms': a.lag_ms,
          'n_pca': a.n_pca, 'alpha': a.alpha, 'calib_s': a.calib_s, 'units': 'workspace units/s',
          'workspace': 'edge targets at unit distance; SX=%g SY=%g counts' % (kinematics.SX, kinematics.SY),
          'heldout': res}
  np.savez(a.out, gate_W=m['gate_W'], gate_b=m['gate_b'], vel_W=m['vel_W'], vel_b=m['vel_b'],
           n_hist=a.n_hist, hist_step=a.hist_step, tick=TICK, meta=json.dumps(meta))
  np.savez(a.out.replace('.npz', '_norm.npz'),
           **{'mu_%s' % s['rec']: s['mu'] for s in train + [test]},
           **{'sd_%s' % s['rec']: s['sd'] for s in train + [test]})
  with open(a.out.replace('.npz', '_results.json'), 'w') as fh:
    json.dump(meta, fh, indent=1)
  print('model -> %s' % a.out)
  plot(test, p, v, a)


def plot(s, p, v, a):
  try:
    import matplotlib
    matplotlib.use('Agg')
    from matplotlib import pyplot as plt
  except ImportError:
    return
  g = s['geom']
  fig, ax = plt.subplots(1, 2, figsize=(11, 5))
  for i in np.nonzero(g['ok'])[0]:
    r0 = event_rows(g['start_ms'][i:i + 1], -300)[0]
    r1 = event_rows(g['end_ms'][i:i + 1], 300)[0]
    path = np.cumsum(p[r0:r1, None] * v[r0:r1], 0) * TICK / 1000.0
    c = 'C%d' % g['target'][i]
    ax[0].plot(path[:, 0], path[:, 1], color=c, alpha=0.35, lw=0.8)
    ax[0].plot(*g['end_xy'][i], 'o', color=c, ms=3)
  for k, xy in NOMINAL.items():
    if k != 7:
      ax[0].text(*(xy * 1.25), 'T%d' % k, ha='center')
  ax[0].set_aspect('equal')
  ax[0].set_title('held-out %s: open-loop decoded cursor paths\n(dots = true touch endpoints)' % s['rec'])
  i = np.nonzero(g['ok'])[0][5]
  r0 = event_rows(g['start_ms'][i:i + 30], -1500)[0]
  r1 = r0 + 1500
  tt = np.arange(r0, r1) * TICK / 1000.0
  ax[1].plot(tt, s['vel'][r0:r1, 0], 'k', lw=1, label='synthetic vx')
  ax[1].plot(tt, s['vel'][r0:r1, 1], 'k--', lw=1, label='synthetic vy')
  ax[1].plot(tt, p[r0:r1] * v[r0:r1, 0], 'C0', lw=1, label='decoded vx')
  ax[1].plot(tt, p[r0:r1] * v[r0:r1, 1], 'C3', lw=1, label='decoded vy')
  ax[1].plot(tt, p[r0:r1] * 5, 'C2', alpha=0.5, label='P(move) x5')
  ax[1].set_xlabel('s (rec time)')
  ax[1].legend(fontsize=7)
  ax[1].set_title('15 s of held-out decoding')
  fig.tight_layout()
  out = a.out.replace('.npz', '_heldout.png')
  fig.savefig(out, dpi=110)
  print('figure:', out)


if __name__ == '__main__':
  main()
