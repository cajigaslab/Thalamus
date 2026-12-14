'''Online reach-target classifier: INTAN stream -> P(target) into the "TargetDecoder" node.

Pipeline (same seams as neural_decoder.py, same feature code as offline training):

  INTAN (30 kHz, 214 ECoG ch + RHX timestamp)
    -> neurosim.features.Decimator (causal, 30k -> 1k, anchored to RHX sample index)
    -> neurosim.features.Features1k (log HG 70-150 Hz + LMP, 10 ms ticks)
    -> per-session z-score -> history stack -> exported linear model (.npz) -> softmax
    -> inject P1..P6,P8 into ANALOG node "TargetDecoder" (one long-lived stream, 100 Hz)

Every tick is logged with its RHX timestamp (= source sample index under neurosim.fake_rhx),
so neurosim.score_online can join predictions to ground-truth trial events exactly.

  python target_decoder.py --model ~/neurosim_cache/target_model.npz --norm-rec 021 \
                           --csv ~/neurosim_cache/online_021.csv
'''
import os
import csv
import time
import asyncio
import argparse
import traceback

import numpy as np
import grpc

from thalamus import thalamus_pb2
from thalamus import thalamus_pb2_grpc
from thalamus.util import IterableQueue

from neurosim import jester
from neurosim.features import TICK
from neurosim.online import OnlineFeatures


class ProbInjector:
  '''One long-lived inject_analog stream carrying N named channels (cf. neural_decoder.Injector).'''

  def __init__(self, stub, node_name, names, interval_ns):
    self.node_name = node_name
    self.queue = IterableQueue()
    self.call = stub.inject_analog(self.queue)   # fire, don't await (client-streaming)
    self.spans = [thalamus_pb2.Span(begin=i, end=i + 1, name=n) for i, n in enumerate(names)]
    self.intervals = [int(interval_ns)] * len(names)

  async def start(self):
    await self.queue.put(thalamus_pb2.InjectAnalogRequest(node=self.node_name))

  async def emit(self, values):
    signal = thalamus_pb2.AnalogResponse(data=[float(v) for v in values], spans=self.spans,
                                         sample_intervals=self.intervals)
    await self.queue.put(thalamus_pb2.InjectAnalogRequest(signal=signal))


class OnlineClassifier:
  def __init__(self, model_path, norm, n_ch, fs_in):
    m = np.load(model_path)
    self.W, self.b = m['W'], m['b']
    self.classes = m['classes']
    assert int(m['tick']) == TICK
    self.feats = OnlineFeatures(n_ch, fs_in, norm[0], norm[1], int(m['n_hist']), int(m['hist_step']))

  def step(self, x, first_index):
    '''x (n, ch) in uV; returns list of (tick_1k_index, probs).'''
    out = []
    for t, X in self.feats.step(x, first_index):
      logit = X @ self.W + self.b
      e = np.exp(logit - logit.max())
      out.append((t, e / e.sum()))
    return out


async def run(args, stub):
  ecog = jester.channel_names(include_sc32=False)
  request = thalamus_pb2.AnalogRequest(node=thalamus_pb2.NodeSelector(name=args.source),
                                       channel_names=['timestamp'] + ecog)
  stream = stub.analog(request)
  print('[target] subscribing to %s: timestamp + %d ECoG channels' % (args.source, len(ecog)),
        flush=True)
  norm = np.load(args.norm)
  mu, sd = norm['mu_%s' % args.norm_rec], norm['sd_%s' % args.norm_rec]
  clf = None
  injector = None
  names = ['P%d' % c for c in np.load(args.model)['classes']]
  fh = open(args.csv, 'w', newline='') if args.csv else None
  w = csv.writer(fh) if fh else None
  if w:
    w.writerow(['tick_1k', 'source_sample', 't_recv_ns', 'compute_us'] + names)
  last_ts = None
  comp_us, gaps, n_pkt, n_tick = [], 0, 0, 0
  t_report = time.perf_counter()
  try:
    async for msg in stream:
      t_recv = time.perf_counter_ns()
      data = np.asarray(msg.data)
      span = {s.name: (s.begin, s.end) for s in msg.spans}
      if 'timestamp' not in span:
        continue
      b, e = span['timestamp']
      ts = data[b:e].astype(np.int64)
      if len(ts) == 0:
        continue
      x = np.empty((len(ts), len(ecog)))
      for j, n in enumerate(ecog):
        b, e = span[n]
        x[:, j] = data[b:e]
      x = (x - 32768.0) * 0.195            # RHX counts -> uV (INTAN node passes raw counts)
      if clf is None or (last_ts is not None and ts[0] != last_ts + 1):
        if clf is not None:
          gaps += 1
          print('[target] timestamp discontinuity %d -> %d; resetting filters'
                % (last_ts, ts[0]), flush=True)
        iv = msg.sample_intervals[0] if msg.sample_intervals else 0
        fs = round(1e9 / iv) if iv else 30000
        clf = OnlineClassifier(args.model, (mu, sd), len(ecog), fs)
        if injector is None:
          injector = ProbInjector(stub, args.target, names, TICK * 1_000_000)
          await injector.start()
        print('[target] fs=%d Hz, model %s, classes %s' % (fs, os.path.basename(args.model),
              clf.classes.tolist()), flush=True)
      last_ts = int(ts[-1])
      t0 = time.perf_counter()
      out = clf.step(x, int(ts[0]))
      dt_us = (time.perf_counter() - t0) * 1e6
      comp_us.append(dt_us)
      n_pkt += 1
      for tick, p in out:
        n_tick += 1
        await injector.emit(p)
        if w:
          w.writerow([tick, tick * 30, t_recv, '%.0f' % dt_us] + ['%.4f' % v for v in p])
      now = time.perf_counter()
      if now - t_report >= args.report_s:
        c = np.array(comp_us)
        best = clf.classes[np.argmax(out[-1][1])] if out else '-'
        print('[target] pkts=%d ticks=%d gaps=%d  compute us p50/p99/max=%.0f/%.0f/%.0f  '
              'src t=%.1fs  argmax=%s' % (n_pkt, n_tick, gaps, np.percentile(c, 50),
              np.percentile(c, 99), c.max(), last_ts / 30000, best), flush=True)
        comp_us.clear()
        t_report = now
        if fh:
          fh.flush()
  finally:
    stream.cancel()
    if fh:
      fh.close()


async def run_forever(args):
  backoff = 1.0
  while True:
    channel = grpc.aio.insecure_channel(args.thalamus)
    try:
      await channel.channel_ready()
      print('[target] connected to %s' % args.thalamus, flush=True)
      backoff = 1.0
      await run(args, thalamus_pb2_grpc.ThalamusStub(channel))
      print('[target] stream ended; reconnecting', flush=True)
    except grpc.aio.AioRpcError as e:
      print('[target] connection lost (%s); reconnecting in %.0fs' % (e.code(), backoff), flush=True)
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
  p = argparse.ArgumentParser(description='Online reach-target classifier')
  p.add_argument('--thalamus', default='localhost:50050')
  p.add_argument('--source', default='INTAN')
  p.add_argument('--target', default='TargetDecoder')
  p.add_argument('--model', default=os.path.join(jester.CACHE_DIR, 'target_model.npz'))
  p.add_argument('--norm', default=None, help='default: <model>_norm.npz')
  p.add_argument('--norm-rec', default='021', help='which session calibration stats to use')
  p.add_argument('--csv', default=None)
  p.add_argument('--report-s', type=float, default=10.0)
  a = p.parse_args()
  a.norm = a.norm or a.model.replace('.npz', '_norm.npz')
  try:
    asyncio.run(run_forever(a))
  except KeyboardInterrupt:
    pass


if __name__ == '__main__':
  main()
