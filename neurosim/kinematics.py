'''Jester touch data -> per-trial reach geometry -> synthetic cursor kinematics on the 10 ms tick grid.

What the files hold (verified 2026-12-14):
  rec0XX.hnd.dat    touchscreen position, 2 x uint16 (x, y) at 1 kHz, same clock as the LFP;
                    (0, 0) = no contact. ReachStart == lift-off from the center (median 0 ms)
                    and TargAq == touch-down on the target (median -3 ms): the trial events
                    are derived from this signal. The in-air path is NOT recorded.
  rec0XX.mocap.dat  2 x int16 at 30 kHz: ch0 = 120 Hz 50%-duty square wave (mocap camera
                    frame sync), ch1 = noise with sparse 3-sample spikes. No kinematics.

Workspace: touch counts relative to the held center, scaled per axis so edge targets sit at
unit distance (x and y count scales differ: ~7.6k vs ~12.9k counts). Targets then form a
square ring numbered counter-clockwise from +x: T1 (1,0) T2 (1,1) T3 (0,1) T4 (-1,1)
T5 (-1,0) T6 (-1,-1) [T7 (0,-1) never shown] T8 (1,-1). Screen up/down sign of +y is not
known from the data and doesn't matter for decoding.

Synthetic path (the in-air part we can't see): straight line from the trial's own center to
its own endpoint over its own duration (TargAq - ReachStart), with either
  'linear'  constant velocity, or
  'minjerk' minimum-jerk position profile (bell-shaped speed; the classic reach model).

  python -m neurosim.kinematics            # summary + figure
'''
import os

import numpy as np

from . import jester
from .features import TICK

SX = 7600.0     # counts per unit, x (median |dx| of T1/T5 across 019-021)
SY = 12900.0    # counts per unit, y (median |dy| of T3)
TARGETS = {1: (1, 0), 2: (1, 1), 3: (0, 1), 4: (-1, 1), 5: (-1, 0), 6: (-1, -1), 7: (0, -1), 8: (1, -1)}


def touch(rec, root=jester.DEFAULT_ROOT):
  '''(n, 2) uint16 memmap at 1 kHz; (0, 0) = no contact.'''
  return np.memmap(os.path.join(root, rec, 'rec%s.hnd.dat' % rec), dtype='<u2', mode='r').reshape(-1, 2)


def _held(u, a, b, min_n=20):
  s = np.asarray(u[max(a, 0):b], dtype=np.float64)
  s = s[(s != 0).all(1)]
  return np.median(s, 0) if len(s) >= min_n else None


def reach_geometry(rec, trials, root=jester.DEFAULT_ROOT):
  '''Per-trial center, endpoint (workspace units, relative to the trial's center) and timing.

  Returns dict: start_ms, end_ms (absolute 1 kHz), dur_ms, start_xy (0,0), end_xy (n,2),
  target, ok mask. Center falls back to the session median when the hold isn't touched.'''
  t = jester.subset(trials, trials['rec'] == rec)
  u = touch(rec, root)
  centers = [_held(u, int(x) - 100, int(x)) for x in t['TargsOn']]
  sess_c = np.median(np.array([c for c in centers if c is not None]), 0)
  ends = [_held(u, int(x) + 20, int(x) + 220) for x in t['TargAq']]
  n = len(t['target'])
  end_xy = np.full((n, 2), np.nan)
  for i in range(n):
    c = centers[i] if centers[i] is not None else sess_c
    if ends[i] is not None:
      end_xy[i] = (ends[i] - c) / (SX, SY)
  return {'target': t['target'], 'trial': t['trial'],
          'start_ms': t['ReachStart'], 'end_ms': t['TargAq'],
          'dur_ms': t['TargAq'] - t['ReachStart'],
          'end_xy': end_xy, 'ok': np.isfinite(end_xy[:, 0]), 'trials': t}


def profile(tau, kind):
  '''Fraction of the path covered, s(tau), and ds/dtau for tau in [0, 1].'''
  tau = np.clip(tau, 0.0, 1.0)
  if kind == 'linear':
    return tau, np.ones_like(tau)
  if kind == 'minjerk':
    return 10 * tau**3 - 15 * tau**4 + 6 * tau**5, 30 * tau**2 * (1 - tau)**2
  raise ValueError(kind)


def tick_kinematics(geom, n_ticks, kind='minjerk', lag_ms=0):
  '''Label every 10 ms tick of a session.

  Returns pos (n_ticks, 2), vel (n_ticks, 2) [units/s], moving (bool), trial_of (int, -1 =
  none). Position is relative to the current trial's center and holds at the endpoint after
  touch-down until the next reach. `lag_ms` shifts kinematics later relative to the neural
  ticks (positive = neural activity leads movement).'''
  pos = np.zeros((n_ticks, 2))
  vel = np.zeros((n_ticks, 2))
  moving = np.zeros(n_ticks, dtype=bool)
  trial_of = np.full(n_ticks, -1)
  t_ms = (np.arange(n_ticks) + 1) * TICK - 1 + lag_ms
  for i in np.nonzero(geom['ok'])[0]:
    s, e = geom['start_ms'][i], geom['end_ms'][i]
    d = (e - s) / 1000.0
    r0 = max(int((s - lag_ms + 1) // TICK) - 1, 0)
    r1 = min(int((e - lag_ms + 1) // TICK) + 1, n_ticks)
    rows = np.arange(r0, r1)
    tau = (t_ms[rows] - s) / (e - s)
    inside = (tau >= 0) & (tau <= 1)
    sfrac, ds = profile(tau, kind)
    pos[rows] = sfrac[:, None] * geom['end_xy'][i]
    vel[rows] = np.where(inside[:, None], ds[:, None] * geom['end_xy'][i] / d, 0.0)
    moving[rows] = inside
    trial_of[rows] = i
  return pos, vel, moving, trial_of


def main():
  tr = jester.load_trials()
  allg = {}
  for rec in jester.RECS:
    g = reach_geometry(rec, tr)
    allg[rec] = g
    print('rec %s: %d reaches, %d with endpoint; duration ms p10/50/90 %s'
          % (rec, len(g['target']), g['ok'].sum(), np.percentile(g['dur_ms'], [10, 50, 90]).round(0)))
    for k in np.unique(g['target']):
      m = (g['target'] == k) & g['ok']
      e = g['end_xy'][m]
      speed = np.hypot(*e.T) / (g['dur_ms'][m] / 1000)
      print('   T%d n%3d endpoint %+.2f %+.2f (sd %.2f %.2f, nominal %s)  mean speed %.1f u/s'
            % (k, m.sum(), *np.median(e, 0), *e.std(0), TARGETS[k], np.median(speed)))
  try:
    import matplotlib
    matplotlib.use('Agg')
    from matplotlib import pyplot as plt
    fig, ax = plt.subplots(1, 2, figsize=(10, 4.5))
    g = allg['019']
    for i in np.nonzero(g['ok'])[0]:
      ax[0].plot([0, g['end_xy'][i, 0]], [0, g['end_xy'][i, 1]], color='C%d' % g['target'][i], alpha=0.25)
    ax[0].set_aspect('equal')
    ax[0].set_title('rec019 synthetic straight paths (workspace units)')
    tau = np.linspace(0, 1, 100)
    for kind in ('linear', 'minjerk'):
      ax[1].plot(tau, profile(tau, kind)[1], label=kind)
    ax[1].set_title('speed profile (x mean speed)')
    ax[1].legend()
    out = os.path.join(jester.CACHE_DIR, 'kinematics_rec019.png')
    fig.tight_layout()
    fig.savefig(out, dpi=110)
    print('figure:', out)
  except ImportError:
    pass


if __name__ == '__main__':
  main()
