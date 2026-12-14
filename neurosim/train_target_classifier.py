'''Offline target classifier for Jester delayed center-out reach (7 targets, chance ~14.3%).

Features: neurosim.features (causal log-HG + LMP, 10 ms ticks) over 214 ECoG channels, stacked
over a short history (default 5 ticks x 50 ms = last 250 ms). Model: z-score -> PCA -> shrinkage
LDA, exported as plain numpy (.npz) so the online decoder is a couple of matmuls + softmax.

Evaluations:
  * time-resolved: a separate model per lag relative to TargsOn / ReachStart (what is decodable when)
  * sliding: ONE model trained on pooled delay+movement windows (what runs online), scored per lag
  * splits: 5-fold stratified on the train recs, and held-out recording (honest cross-session)

Usage:
  python -m neurosim.train_target_classifier --train 019 020 --test 021
'''
import os
import json
import time
import argparse

import numpy as np
from sklearn.decomposition import PCA
from sklearn.discriminant_analysis import LinearDiscriminantAnalysis
from sklearn.model_selection import StratifiedKFold

from . import jester
from .features import features_for_file, stack_history, TICK

CACHE = jester.CACHE_DIR


def rec_features(rec, root):
  path = os.path.join(CACHE, 'feats_rec%s.npz' % rec)
  if os.path.exists(path):
    d = np.load(path)
    return d['tick_idx'], d['feats']
  t0 = time.time()
  ti, f = features_for_file(jester.ecog_lfp(rec, root))
  os.makedirs(CACHE, exist_ok=True)
  np.savez(path, tick_idx=ti, feats=f)
  print('  features rec %s: %s in %.1fs -> %s' % (rec, f.shape, time.time() - t0, path))
  return ti, f


def session_norm(feats, calib_ticks):
  '''Per-session z-score from the first `calib_ticks` ticks (an unsupervised calibration block).'''
  c = feats[:calib_ticks]
  return c.mean(0), c.std(0) + 1e-6


def event_rows(ev_ms, lag_ms):
  '''Feature row of the latest tick at or before (event + lag).'''
  t = np.floor(ev_ms + lag_ms).astype(np.int64)
  return (t + 1) // TICK - 1


class Model:
  def __init__(self, n_pca, n_hist, hist_step):
    self.n_pca, self.n_hist, self.hist_step = n_pca, n_hist, hist_step

  def fit(self, X, y):
    self.pca = PCA(self.n_pca, random_state=0).fit(X)
    self.lda = LinearDiscriminantAnalysis(solver='lsqr', shrinkage='auto').fit(self.pca.transform(X), y)
    self.classes = self.lda.classes_
    return self

  def proba(self, X):
    return self.lda.predict_proba(self.pca.transform(X))

  def export(self, path, extra):
    # Fold PCA into LDA: logits = (X - pca_mean) @ (components.T @ coef.T) + intercept
    W = self.pca.components_.T @ self.lda.coef_.T                     # (D, C)
    b = self.lda.intercept_ - self.pca.mean_ @ W
    np.savez(path, W=W.astype(np.float64), b=b, classes=self.classes,
             n_hist=self.n_hist, hist_step=self.hist_step, tick=TICK,
             meta=json.dumps(extra))


def softmax_logits(X, W, b):
  z = X @ W + b
  z -= z.max(1, keepdims=True)
  e = np.exp(z)
  return e / e.sum(1, keepdims=True)


def metrics(P, y, classes):
  pred = classes[P.argmax(1)]
  ci = np.searchsorted(classes, y)
  ll = -np.mean(np.log(np.maximum(P[np.arange(len(y)), ci], 1e-12)))
  return float((pred == y).mean()), float(ll)


def build(sessions, ev, lag, n_hist, hist_step):
  Xs, ys = [], []
  for s in sessions:
    rows = event_rows(s['trials'][ev], lag)
    Xs.append(stack_history(s['z'], rows, n_hist, hist_step))
    ys.append(s['trials']['target'])
  return np.concatenate(Xs), np.concatenate(ys)


def main():
  p = argparse.ArgumentParser()
  p.add_argument('--root', default=jester.DEFAULT_ROOT)
  p.add_argument('--train', nargs='+', default=['019', '020'])
  p.add_argument('--test', nargs='*', default=['021'])
  p.add_argument('--n-pca', type=int, default=60)
  p.add_argument('--n-hist', type=int, default=5)
  p.add_argument('--hist-step', type=int, default=5, help='ticks between history taps')
  p.add_argument('--calib-s', type=float, default=300.0,
                 help='per-session z-score calibration block (first N seconds)')
  p.add_argument('--slide-from', default='ReachStart:-100', help='sliding-model window start event:lag_ms')
  p.add_argument('--slide-to', default='ReachStart:400')
  p.add_argument('--out', default=os.path.join(CACHE, 'target_model.npz'))
  a = p.parse_args()

  trials = jester.load_trials(a.root)
  calib_ticks = int(a.calib_s * 1000 / TICK)
  S = {}
  for rec in a.train + a.test:
    ti, f = rec_features(rec, a.root)
    mu, sd = session_norm(f, calib_ticks)
    S[rec] = {'z': ((f - mu) / sd).astype(np.float32), 'mu': mu, 'sd': sd,
              'trials': jester.subset(trials, trials['rec'] == rec)}
  train = [S[r] for r in a.train]
  test = [S[r] for r in a.test]
  classes = np.unique(trials['target'])
  print('train %s (%d trials), test %s (%d trials), classes %s, chance %.3f'
        % (a.train, sum(len(s['trials']['target']) for s in train),
           a.test, sum(len(s['trials']['target']) for s in test), classes.tolist(), 1 / len(classes)))

  results = {'time_resolved': [], 'sliding': []}
  grids = [('TargsOn', range(-200, 1001, 100)), ('ReachStart', range(-500, 501, 100))]

  # 1) time-resolved: one model per lag
  print('\n[time-resolved]  acc: 5-fold CV on train | held-out test')
  for ev, lags in grids:
    for lag in lags:
      X, y = build(train, ev, lag, a.n_hist, a.hist_step)
      cv = []
      for tr, te in StratifiedKFold(5, shuffle=True, random_state=0).split(X, y):
        m = Model(a.n_pca, a.n_hist, a.hist_step).fit(X[tr], y[tr])
        cv.append(metrics(m.proba(X[te]), y[te], m.classes)[0])
      row = {'event': ev, 'lag': lag, 'cv_acc': float(np.mean(cv))}
      if test:
        m = Model(a.n_pca, a.n_hist, a.hist_step).fit(X, y)
        Xt, yt = build(test, ev, lag, a.n_hist, a.hist_step)
        row['test_acc'], row['test_ll'] = metrics(m.proba(Xt), yt, m.classes)
      results['time_resolved'].append(row)
      print('  %-10s %+5d ms   cv %.3f   test %s' % (ev, lag, row['cv_acc'],
            '%.3f' % row['test_acc'] if test else '-'))

  # 2) sliding model: pooled windows between two events (this is the online model)
  ev0, l0 = a.slide_from.split(':')
  ev1, l1 = a.slide_to.split(':')
  Xs, ys = [], []
  for s in train:
    t = s['trials']
    for i in range(len(t['target'])):
      r0 = event_rows(t[ev0][i:i + 1], float(l0))[0]
      r1 = event_rows(t[ev1][i:i + 1], float(l1))[0]
      rows = np.arange(r0, r1 + 1, 5)   # every 50 ms
      Xs.append(stack_history(s['z'], rows, a.n_hist, a.hist_step))
      ys.append(np.full(len(rows), t['target'][i]))
  X, y = np.concatenate(Xs), np.concatenate(ys)
  slide = Model(a.n_pca, a.n_hist, a.hist_step).fit(X, y)
  print('\n[sliding model] trained on %d windows (%s+%s .. %s+%s ms)' % (len(y), ev0, l0, ev1, l1))
  for ev, lags in grids:
    for lag in lags:
      row = {'event': ev, 'lag': lag}
      Xtr, ytr = build(train, ev, lag, a.n_hist, a.hist_step)
      row['train_acc'] = metrics(slide.proba(Xtr), ytr, slide.classes)[0]
      if test:
        Xt, yt = build(test, ev, lag, a.n_hist, a.hist_step)
        row['test_acc'], row['test_ll'] = metrics(slide.proba(Xt), yt, slide.classes)
      results['sliding'].append(row)
      print('  %-10s %+5d ms   train %.3f   test %s' % (ev, lag, row['train_acc'],
            '%.3f (ll %.2f)' % (row['test_acc'], row['test_ll']) if test else '-'))

  extra = {'train': a.train, 'test': a.test, 'n_pca': a.n_pca, 'calib_s': a.calib_s,
           'slide': [a.slide_from, a.slide_to], 'channels': 'ECoG 214 (A-000..B-085)',
           'features': 'log HG 70-150 + LMP<4Hz, 10ms ticks'}
  slide.export(a.out, extra)
  # Per-session normalization for every rec we saw, so online replay can use the same stats.
  np.savez(a.out.replace('.npz', '_norm.npz'),
           **{'mu_%s' % r: S[r]['mu'] for r in S}, **{'sd_%s' % r: S[r]['sd'] for r in S})
  with open(a.out.replace('.npz', '_results.json'), 'w') as fh:
    json.dump(results, fh, indent=1)
  print('\nmodel -> %s' % a.out)

  # Sanity: exported numpy model == sklearn model
  Xt, yt = build(test or train, 'ReachStart', 0, a.n_hist, a.hist_step)
  d = np.load(a.out)
  assert np.allclose(softmax_logits(Xt, d['W'], d['b']), slide.proba(Xt), atol=1e-6)
  print('export parity ok')


if __name__ == '__main__':
  main()
