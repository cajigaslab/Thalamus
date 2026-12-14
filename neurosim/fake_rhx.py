'''Fake Intan RHX TCP server: replays Jester as if it were being recorded live.

The real C++ INTAN node (src/intan_node.cpp) connects to this exactly as it would to RHX:
point its Address at this host (configs/jester_replay.json) and press Running.

Protocol (only what intan_node.cpp uses):
  command port (5000), text, ';'-terminated:
    execute clearalldataoutputs      -> disable all channels
    set <CH>.tcpdataoutputenabled true
    get sampleratehertz              -> reply "Return: SampleRateHertz 30000"
    set runmode record | run         -> start streaming
    set runmode stop                 -> stop
    livenotes ...                    -> logged, ignored
  waveform port (5001), binary, per block:
    uint32 magic 0x2ef07a08, then 128 frames of (uint32 timestamp, uint16 x n_enabled)
    channels in RHX order (port letter, then channel number), values 32768 + uV/0.195.

Source: 214 ECoG channels (1 kHz LFP, polyphase-upsampled to 30 kHz) as A-000..A-127,
B-000..B-085, plus 32 SC32 microdrive channels at native 30 kHz as C-000..C-031.

**Frame timestamp = absolute 30 kHz sample index in the source recording.** Every packet
downstream can be joined to ground-truth trial events by that number, which is how
score_online.py measures accuracy. (Real RHX also sends a sample counter.)

Trial events (TargsOn/Go/ReachStart + target) are optionally published to Thalamus over the
`log` RPC when the stream passes them, for STORAGE2 and the operator. Decoders must NOT read them.

Usage:
  python -m neurosim.fake_rhx --rec 019                       # wait for INTAN node, stream rec019
  python -m neurosim.fake_rhx --rec 021 --start-s 300 --events localhost:50050
  python -m neurosim.fake_rhx --selftest                      # client-side protocol test, no Thalamus
'''
import os
import sys
import time
import struct
import asyncio
import argparse

import numpy as np
import scipy.signal as ss

from . import jester

FS = jester.FS_RAW
UP = FS // jester.FS_LFP          # 30
BLOCK = 128
MAGIC = 0x2ef07a08
UV_PER_BIT = 0.195
GROUP = 15                        # blocks per 64 ms RHX flush at 30 kHz (1920 samples)


def rhx_sort_key(name):
  port, num = name.split('-')
  return (port, int(num))


class Source:
  '''Random access to the 246-channel stream as uint16 counts, by absolute 30 kHz index.'''

  def __init__(self, rec, root, noise_uv=0.0, sc32_gain=1.0, seed=0):
    self.lfp = jester.ecog_lfp(rec, root)
    self.mu = jester.sc32_mu(rec, root)
    self.names = jester.channel_names(include_sc32=True)
    self.col = {n: i for i, n in enumerate(self.names)}
    self.n_samples = min(self.lfp.shape[0] * UP, self.mu.shape[0])
    self.noise_uv = noise_uv
    self.sc32_gain = sc32_gain
    self.rng = np.random.default_rng(seed)
    # Linear-phase lowpass interpolation filter, 16 taps per polyphase branch.
    self.h = ss.firwin(2 * 8 * UP + 1, 450.0, fs=FS) * UP
    self.delay = (len(self.h) - 1) // 2            # 240 samples = 8 ms, compensated below
    self.pad = self.delay // UP + 1

  def ecog(self, a, n):
    '''(n, 214) float uV for absolute 30 kHz indices [a, a+n); a, n multiples of 30.

    Stateless per call: reads `pad` LFP samples either side, so chunks join seamlessly and
    the filter delay is removed (the replay may look 8 ms ahead; a live source could not,
    but this keeps timestamps = true source time).'''
    s0, s1 = a // UP - self.pad, (a + n) // UP + self.pad
    u = np.zeros((s1 - s0, jester.N_ECOG), dtype=np.float64)
    lo, hi = max(s0, 0), min(s1, self.lfp.shape[0])
    if hi > lo:
      u[lo - s0:hi - s0] = self.lfp[lo:hi]
    y = ss.upfirdn(self.h, u, up=UP, axis=0)
    start = (a - s0 * UP) + self.delay   # output index whose content is source time `a`
    return y[start:start + n]

  def counts(self, a, n, cols):
    '''(n, len(cols)) uint16 for absolute indices [a, a+n) and source columns `cols`.'''
    out = np.full((n, len(cols)), 32768.0)
    cols = np.asarray(cols)
    ecog_mask = cols < jester.N_ECOG
    if ecog_mask.any():
      x = self.ecog(a, n)[:, cols[ecog_mask]]
      if self.noise_uv > 0:
        x = x + self.rng.standard_normal(x.shape) * self.noise_uv
      out[:, ecog_mask] += x / UV_PER_BIT
    sc_mask = (cols >= jester.N_ECOG) & (cols < jester.N_ECOG + jester.N_SC32)
    if sc_mask.any():
      m = np.asarray(self.mu[a:a + n], dtype=np.float64)
      out[:len(m), sc_mask] += m[:, cols[sc_mask] - jester.N_ECOG] * self.sc32_gain
    return np.clip(np.rint(out), 0, 65535).astype('<u2')


def pack_blocks(ts0, data):
  '''data (k*128, n_ch) uint16 -> bytes of k RHX waveform blocks; timestamps ts0, ts0+1, ...'''
  n, n_ch = data.shape
  k = n // BLOCK
  frame = np.dtype([('ts', '<u4'), ('d', '<u2', (n_ch,))])
  blocks = np.dtype([('magic', '<u4'), ('f', frame, (BLOCK,))])
  arr = np.empty(k, dtype=blocks)
  arr['magic'] = MAGIC
  arr['f']['ts'] = (ts0 + np.arange(k * BLOCK, dtype=np.uint64)).reshape(k, BLOCK).astype(np.uint32)
  arr['f']['d'] = data[:k * BLOCK].reshape(k, BLOCK, n_ch)
  return arr.tobytes()


class EventPublisher:
  '''Publishes trial events to Thalamus over one long-lived `log` stream.'''

  def __init__(self, rec, root, target):
    self.target = target
    tr = jester.load_trials(root)
    tr = jester.subset(tr, tr['rec'] == rec)
    ev = []
    for i in range(len(tr['target'])):
      for name in ('TargsOn', 'Go', 'ReachStart', 'TargAq'):
        ev.append((int(tr[name][i] * UP), 'jester rec=%s trial=%d target=%d event=%s'
                   % (rec, tr['trial'][i], tr['target'][i], name)))
    self.events = sorted(ev)
    self.i = 0
    self.queue = None

  async def connect(self):
    import grpc
    from thalamus import thalamus_pb2_grpc
    from thalamus.util import IterableQueue
    self.pb2 = __import__('thalamus.thalamus_pb2', fromlist=['x'])
    self.channel = grpc.aio.insecure_channel(self.target)
    await self.channel.channel_ready()
    self.queue = IterableQueue()
    self.call = thalamus_pb2_grpc.ThalamusStub(self.channel).log(self.queue)

  def seek(self, sample):
    while self.i < len(self.events) and self.events[self.i][0] < sample:
      self.i += 1

  async def advance(self, sample):
    '''Emit every event with source sample < `sample` (the stream just passed them).'''
    while self.i < len(self.events) and self.events[self.i][0] < sample:
      s, text = self.events[self.i]
      self.i += 1
      if self.queue is not None:
        await self.queue.put(self.pb2.Text(text='%s sample=%d' % (text, s),
                                           time=int(time.perf_counter() * 1e9)))


class Server:
  def __init__(self, args):
    self.args = args
    self.src = Source(args.rec, args.root, args.noise_uv, args.sc32_gain)
    self.enabled = []
    self.running = asyncio.Event()
    self.wave_writer = None
    self.pos = int(args.start_s * FS) // (GROUP * BLOCK) * (GROUP * BLOCK)
    self.events = EventPublisher(args.rec, args.root, args.events) if args.events else None
    if self.events:
      self.events.seek(self.pos)
    print('[fake_rhx] rec %s: %.1f s, %d channels available, start at %.1f s'
          % (args.rec, self.src.n_samples / FS, len(self.src.names), self.pos / FS), flush=True)

  # ---- command port -------------------------------------------------------------------
  async def on_command(self, reader, writer):
    peer = writer.get_extra_info('peername')
    print('[fake_rhx] command client %s' % (peer,), flush=True)
    buf = ''
    try:
      while True:
        chunk = await reader.read(65536)
        if not chunk:
          break
        buf += chunk.decode('ascii', 'replace')
        while ';' in buf:
          cmd, buf = buf.split(';', 1)
          reply = self.handle(cmd.strip())
          if reply:
            writer.write(reply.encode())
            await writer.drain()
    finally:
      print('[fake_rhx] command client gone', flush=True)
      self.running.clear()

  def handle(self, cmd):
    low = cmd.lower()
    if not cmd:
      return None
    if low == 'execute clearalldataoutputs':
      self.enabled = []
    elif low.startswith('set ') and low.endswith('.tcpdataoutputenabled true'):
      name = cmd.split()[1].rsplit('.', 1)[0]
      if name not in self.src.col:
        print('[fake_rhx] WARNING: unknown channel %s (will stream mid-scale)' % name, flush=True)
      if name not in self.enabled:
        self.enabled.append(name)
    elif low == 'get sampleratehertz':
      return 'Return: SampleRateHertz %d\n' % FS
    elif low in ('set runmode record', 'set runmode run'):
      self.enabled.sort(key=rhx_sort_key)
      print('[fake_rhx] RUN: %d channels (%s .. %s)' % (len(self.enabled),
            self.enabled[0] if self.enabled else '-', self.enabled[-1] if self.enabled else '-'),
            flush=True)
      self.running.set()
    elif low == 'set runmode stop':
      print('[fake_rhx] STOP', flush=True)
      self.running.clear()
    elif low.startswith('livenotes'):
      pass
    else:
      print('[fake_rhx] ignored command: %r' % cmd, flush=True)
    return None

  # ---- waveform port ------------------------------------------------------------------
  async def on_waveform(self, reader, writer):
    print('[fake_rhx] waveform client %s' % (writer.get_extra_info('peername'),), flush=True)
    if self.wave_writer is not None:
      self.wave_writer.close()
    self.wave_writer = writer
    try:
      await reader.read()   # returns at EOF; we never expect client data
    finally:
      if self.wave_writer is writer:
        self.wave_writer = None

  async def stream(self):
    a = self.args
    group_samples = GROUP * BLOCK
    period = BLOCK / FS / a.speed
    stats = {'blocks': 0, 'late_ms': [], 'drain_ms': []}
    last_report = time.monotonic()
    while True:
      await self.running.wait()
      if self.wave_writer is None:
        await asyncio.sleep(0.05)
        continue
      writer = self.wave_writer
      cols = [self.src.col.get(n, 10**9) for n in self.enabled]
      loop = asyncio.get_running_loop()

      def produce(pos):
        # Runs in a worker thread (numpy releases the GIL) so the event loop keeps
        # sending on schedule; ~16 ms per 64 ms group at 246 ch.
        return pack_blocks(pos, self.src.counts(pos, group_samples, cols))

      def wrap(pos):
        if pos + group_samples > self.src.n_samples:
          return 0 if a.loop else None
        return pos

      self.pos = wrap(self.pos)
      nxt = loop.run_in_executor(None, produce, self.pos) if self.pos is not None else None
      t0 = time.monotonic()
      k = 0                       # blocks sent since (re)start of this run
      while self.running.is_set() and self.wave_writer is writer:
        if nxt is None:
          print('[fake_rhx] end of recording', flush=True)
          self.running.clear()
          break
        payload = await nxt
        if self.events and self.events.i > 0 and self.pos == 0:
          self.events.i = 0
        following = wrap(self.pos + group_samples)
        nxt = loop.run_in_executor(None, produce, following) if following is not None else None
        if a.cadence == 'rhx':
          # RHX can only flush a group once its last block has been acquired.
          sends = [(t0 + (k + GROUP) * period, payload)]
        else:
          bsz = len(payload) // GROUP
          sends = [(t0 + (k + j + 1) * period, payload[j * bsz:(j + 1) * bsz]) for j in range(GROUP)]
        for due, chunk in sends:
          delay = due - time.monotonic()
          if delay > 0:
            await asyncio.sleep(delay)
          stats['late_ms'].append((time.monotonic() - due) * 1e3)
          td = time.monotonic()
          writer.write(chunk)
          try:
            await writer.drain()
          except (ConnectionError, OSError):
            print('[fake_rhx] waveform client dropped', flush=True)
            break
          stats['drain_ms'].append((time.monotonic() - td) * 1e3)
        k += GROUP
        stats['blocks'] += GROUP
        if self.events:
          await self.events.advance(self.pos + group_samples)
        self.pos = following if following is not None else self.pos + group_samples
        now = time.monotonic()
        if now - last_report >= a.report_s:
          late = np.array(stats['late_ms'])
          dr = np.array(stats['drain_ms'])
          print('[fake_rhx] t=%7.1fs src  blocks=%d  send-late ms p50/p99/max=%.2f/%.2f/%.2f  '
                'drain ms p99/max=%.2f/%.2f  behind=%.1f ms'
                % (self.pos / FS, stats['blocks'], np.percentile(late, 50), np.percentile(late, 99),
                   late.max(), np.percentile(dr, 99), dr.max(),
                   (now - (t0 + k * period)) * 1e3), flush=True)
          stats['late_ms'].clear()
          stats['drain_ms'].clear()
          last_report = now

  async def run(self):
    a = self.args
    if self.events:
      # Connect in the background: the RHX ports must be listening before Thalamus's INTAN
      # node tries them, and Thalamus may not be up yet. Events before connect are skipped.
      async def connect_events():
        await self.events.connect()
        print('[fake_rhx] publishing trial events to %s log' % a.events, flush=True)
      self._events_task = asyncio.create_task(connect_events())
    s1 = await asyncio.start_server(self.on_command, a.host, a.command_port)
    s2 = await asyncio.start_server(self.on_waveform, a.host, a.waveform_port)
    print('[fake_rhx] listening on %s:%d (cmd) %s:%d (waveform), cadence=%s'
          % (a.host, a.command_port, a.host, a.waveform_port, a.cadence), flush=True)
    async with s1, s2:
      await self.stream()


# ---- selftest: play the INTAN node's side of the protocol --------------------------------
async def selftest(args):
  names = ['A-000', 'A-005', 'B-010', 'C-003']
  srv = Server(args)
  task = asyncio.create_task(srv.run())
  await asyncio.sleep(0.5)
  cr, cw = await asyncio.open_connection('127.0.0.1', args.command_port)
  wr, ww = await asyncio.open_connection('127.0.0.1', args.waveform_port)
  cmds = 'execute clearalldataoutputs;\n' + ''.join(
      'set %s.tcpdataoutputenabled true;\n' % n for n in reversed(names)) + 'get sampleratehertz;\n'
  cw.write(cmds.encode())
  await cw.drain()
  reply = (await asyncio.wait_for(cr.read(1024), 5)).decode()
  toks = reply.split(' ')
  assert toks[-3].endswith('Return:') and toks[-2] == 'SampleRateHertz' and toks[-1].strip() == '30000', reply
  cw.write(b'set runmode record;\n')
  await cw.drain()
  n_ch = len(names)
  pkt = 4 + BLOCK * (4 + 2 * n_ch)
  t0 = time.monotonic()
  raw = await asyncio.wait_for(wr.readexactly(pkt * GROUP * 4), 10)
  dt = time.monotonic() - t0
  cw.write(b'set runmode stop;\n')
  await cw.drain()
  # Parse like intan_node.cpp
  ts_all, data = [], []
  for b in range(GROUP * 4):
    blk = raw[b * pkt:(b + 1) * pkt]
    assert struct.unpack('<I', blk[:4])[0] == MAGIC
    fr = np.frombuffer(blk[4:], dtype=np.dtype([('ts', '<u4'), ('d', '<u2', (n_ch,))]))
    ts_all.append(fr['ts'])
    data.append(fr['d'])
  ts = np.concatenate(ts_all)
  d = np.concatenate(data).astype(float)
  assert np.all(np.diff(ts) == 1), 'timestamps not contiguous'
  assert ts[0] == srv.pos - GROUP * BLOCK * 4 or ts[0] % (GROUP * BLOCK) == 0
  # Content check: upsampled ECoG at sample multiples of 30 equals the 1 kHz LFP.
  order = sorted(names, key=rhx_sort_key)
  a0 = int(ts[0])
  first = (-a0) % UP
  lfp_idx = (a0 + first + np.arange(0, len(ts) - first, UP)) // UP
  for j, n in enumerate(order):
    if n.startswith('C'):
      ref = 32768 + np.asarray(srv.src.mu[a0:a0 + len(ts), srv.src.col[n] - jester.N_ECOG], dtype=float)
      assert np.allclose(d[:, j], ref), n
      continue
    got = (d[first::UP, j] - 32768) * UV_PER_BIT
    ref = np.asarray(srv.src.lfp[lfp_idx, srv.src.col[n]])
    err = np.abs(got[:len(ref)] - ref)
    print('  %s: |upsampled - lfp| at grid points: median %.2f uV, max %.2f uV (signal std %.0f uV)'
          % (n, np.median(err), err.max(), ref.std()))
    assert np.median(err) < 5.0, n
  print('selftest ok: %d blocks, order %s, rate %.2fx realtime-expected'
        % (len(ts) // BLOCK, order, (len(ts) / FS) / dt / args.speed))
  task.cancel()


def main():
  p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
  p.add_argument('--root', default=jester.DEFAULT_ROOT)
  p.add_argument('--rec', default='019')
  p.add_argument('--start-s', type=float, default=0.0)
  p.add_argument('--loop', action='store_true')
  p.add_argument('--speed', type=float, default=1.0, help='1.0 = real time (use >1 only for smoke tests)')
  p.add_argument('--cadence', choices=('rhx', 'smooth'), default='rhx',
                 help='rhx: 15-block bursts every 64 ms like RHX; smooth: one block per 4.27 ms')
  p.add_argument('--noise-uv', type=float, default=0.0, help='add white noise (uV rms) to ECoG')
  p.add_argument('--sc32-gain', type=float, default=1.0, help='SC32 mu.dat counts -> RHX counts')
  p.add_argument('--host', default='127.0.0.1')
  p.add_argument('--command-port', type=int, default=5000)
  p.add_argument('--waveform-port', type=int, default=5001)
  p.add_argument('--events', default=None, metavar='HOST:PORT',
                 help='publish trial events to Thalamus log RPC (e.g. localhost:50050)')
  p.add_argument('--report-s', type=float, default=10.0)
  p.add_argument('--selftest', action='store_true')
  a = p.parse_args()
  if a.selftest:
    a.command_port, a.waveform_port, a.events = 15000, 15001, None
    a.start_s = a.start_s or 100.0
    asyncio.run(selftest(a))
    return
  try:
    asyncio.run(Server(a).run())
  except KeyboardInterrupt:
    pass


if __name__ == '__main__':
  main()
