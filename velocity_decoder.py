'''Online two-stage reach decoder: INTAN -> P(move) x velocity -> X/Y into the "Decoder" node.

  gate      P(move) = sigmoid(X @ gate_W + gate_b)
  velocity  v_hat   = X @ vel_W + vel_b                   (workspace units/s; edge target = 1)
  output    v       = P(move) * v_hat
            j       = v / v_full, scaled down as a vector if |j|>1 (keeps direction)

`j` is a joystick-equivalent deflection: point a joystick task at joystick_node="Decoder" in
control_mode "cumulative" (or "blend") and the Rust task integrates it (c += j*S*dt), exactly
the contract of neural_decoder.py --emit-mode velocity. No Rust/C++ change.

Every tick is logged with its RHX timestamp so neurosim.score_online velocity can rebuild the
per-trial cursor and compare it to the offline evaluation.

  python velocity_decoder.py --norm-rec 021 --csv ~/neurosim_cache/online_vel_021.csv
'''
import os
import csv
import time
import asyncio
import argparse
import traceback

import numpy as np
import grpc

from thalamus import thalamus_pb2_grpc

from neural_decoder import Injector
from neurosim import jester
from neurosim.features import TICK
from neurosim.online import intan_ticks


def log(msg):
  print('[velocity] ' + msg, flush=True)


async def run(a, stub):
  m = np.load(a.model)
  assert int(m['tick']) == TICK
  norm = np.load(a.norm)
  mu, sd = norm['mu_%s' % a.norm_rec], norm['sd_%s' % a.norm_rec]
  injector = Injector(stub, a.target)
  await injector.start()
  log('injecting X/Y (joystick-equivalent velocity, v_full=%.1f u/s) into "%s"' % (a.v_full, a.target))
  fh = open(a.csv, 'w', newline='') if a.csv else None
  w = csv.writer(fh) if fh else None
  if w:
    w.writerow(['tick_1k', 'source_sample', 't_recv_ns', 'compute_us', 'p_move', 'vx_hat', 'vy_hat', 'jx', 'jy'])
  comp, n_tick, t_rep = [], 0, time.perf_counter()
  last_tick, last_p = -1, float('nan')
  try:
    async for t_recv, cus, ticks in intan_ticks(stub, a.source, mu, sd, m['n_hist'], m['hist_step'], log):
      t0 = time.perf_counter()
      for tick, X in ticks:
        p = 1.0 / (1.0 + np.exp(-(X @ m['gate_W'] + m['gate_b'])))
        v = X @ m['vel_W'] + m['vel_b']
        j = p * v / a.v_full
        mag = np.hypot(*j)
        if mag > 1.0:
          j = j / mag
        await injector.emit(j[0], j[1], TICK * 1_000_000)
        n_tick += 1
        last_tick, last_p = tick, p
        if w:
          w.writerow([tick, tick * 30, t_recv, '%.0f' % cus, '%.4f' % p, '%.4f' % v[0], '%.4f' % v[1],
                      '%.4f' % j[0], '%.4f' % j[1]])
      comp.append(cus + (time.perf_counter() - t0) * 1e6)
      now = time.perf_counter()
      if now - t_rep >= a.report_s:
        c = np.array(comp)
        log('ticks=%d  compute us p50/p99/max=%.0f/%.0f/%.0f  src t=%.1fs  p_move=%.2f'
            % (n_tick, np.percentile(c, 50), np.percentile(c, 99), c.max(), last_tick / 1000, last_p))
        comp.clear()
        t_rep = now
        if fh:
          fh.flush()
  finally:
    if fh:
      fh.close()


async def run_forever(a):
  backoff = 1.0
  while True:
    channel = grpc.aio.insecure_channel(a.thalamus)
    try:
      await channel.channel_ready()
      log('connected to %s' % a.thalamus)
      backoff = 1.0
      await run(a, thalamus_pb2_grpc.ThalamusStub(channel))
      log('stream ended; reconnecting')
    except grpc.aio.AioRpcError as e:
      log('connection lost (%s); reconnecting in %.0fs' % (e.code(), backoff))
    except Exception:
      traceback.print_exc()
    finally:
      try:
        await channel.close()
      except Exception:
        pass
    await asyncio.sleep(backoff)
    backoff = min(backoff * 2, 10.0)


def main():
  p = argparse.ArgumentParser(description='Online movement-gate x velocity decoder')
  p.add_argument('--thalamus', default='localhost:50050')
  p.add_argument('--source', default='INTAN')
  p.add_argument('--target', default='Decoder')
  p.add_argument('--model', default=os.path.join(jester.CACHE_DIR, 'velocity_model.npz'))
  p.add_argument('--norm', default=None, help='default: <model>_norm.npz')
  p.add_argument('--norm-rec', default='021')
  p.add_argument('--v-full', type=float, default=8.0, help='workspace speed (u/s) mapped to full deflection')
  p.add_argument('--csv', default=None)
  p.add_argument('--report-s', type=float, default=30.0)
  a = p.parse_args()
  a.norm = a.norm or a.model.replace('.npz', '_norm.npz')
  try:
    asyncio.run(run_forever(a))
  except KeyboardInterrupt:
    pass


if __name__ == '__main__':
  main()
