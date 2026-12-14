'''Shared online feature stage for every live decoder (target classifier, velocity decoder).

  30 kHz packet -> Decimator -> Features1k -> session z-score -> history ring -> X per tick

X matches neurosim.features.stack_history() on the offline z-scored features, so any linear
model trained offline (exported as W, b) applies unchanged.
'''
import numpy as np

from .features import Decimator, Features1k


class OnlineFeatures:
  def __init__(self, n_ch, fs_in, mu, sd, n_hist, hist_step):
    self.mu, self.sd = mu, sd
    self.n_hist, self.hist_step = int(n_hist), int(hist_step)
    factor = int(round(fs_in / 1000))
    self.dec = Decimator(n_ch, fs_in=fs_in, factor=factor) if factor > 1 else None
    self.fx = Features1k(n_ch)
    self.ring = np.zeros(((self.n_hist - 1) * self.hist_step + 1, 2 * n_ch))
    self.n_ticks = 0

  def step(self, x, first_index):
    '''x (n, ch) in uV with absolute first sample index -> list of (tick_1k_index, X vector).'''
    if self.dec is not None:
      x, first_index = self.dec(x, first_index)
    ticks, feats = self.fx(x, first_index)
    out = []
    for t, f in zip(ticks, feats):
      z = (f - self.mu) / self.sd
      self.ring = np.roll(self.ring, 1, axis=0)
      if self.n_ticks == 0:
        self.ring[:] = z           # offline clips history at row 0 the same way
      self.ring[0] = z
      self.n_ticks += 1
      out.append((int(t), self.ring[::self.hist_step][:self.n_hist].reshape(-1)))
    return out


async def intan_ticks(stub, source, mu, sd, n_hist, hist_step, log=print):
  '''Subscribe to the INTAN node (timestamp + 214 ECoG) and yield, per packet,
  (t_recv_ns, compute_us, [(tick_1k_index, X), ...]). Resets filters on timestamp gaps.'''
  import time
  from thalamus import thalamus_pb2
  from . import jester
  ecog = jester.channel_names(include_sc32=False)
  stream = stub.analog(thalamus_pb2.AnalogRequest(
      node=thalamus_pb2.NodeSelector(name=source), channel_names=['timestamp'] + ecog))
  log('subscribing to %s: timestamp + %d ECoG channels' % (source, len(ecog)))
  feats, last_ts = None, None
  try:
    async for msg in stream:
      t_recv = time.perf_counter_ns()
      span = {s.name: (s.begin, s.end) for s in msg.spans}
      if 'timestamp' not in span:
        continue
      data = np.asarray(msg.data)
      b, e = span['timestamp']
      ts = data[b:e].astype(np.int64)
      if len(ts) == 0:
        continue
      x = np.empty((len(ts), len(ecog)))
      for j, n in enumerate(ecog):
        b, e = span[n]
        x[:, j] = data[b:e]
      x = (x - 32768.0) * 0.195            # RHX counts -> uV
      if feats is None or ts[0] != last_ts + 1:
        if feats is not None:
          log('timestamp discontinuity %d -> %d; resetting filters' % (last_ts, ts[0]))
        iv = msg.sample_intervals[0] if msg.sample_intervals else 0
        feats = OnlineFeatures(len(ecog), round(1e9 / iv) if iv else 30000, mu, sd, n_hist, hist_step)
      last_ts = int(ts[-1])
      t0 = time.perf_counter()
      out = feats.step(x, int(ts[0]))
      yield t_recv, (time.perf_counter() - t0) * 1e6, out
  finally:
    stream.cancel()
