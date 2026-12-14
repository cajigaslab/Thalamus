'''Write configs/jester_replay.json: a minimal Thalamus config for the Jester replay testbed.

Separate from eevee.json on purpose -- the live rig config is never touched. Note that the
running app rewrites its config file on shutdown, so regenerate this if it drifts.

  python -m neurosim.make_replay_config [--no-sc32] [--out configs/jester_replay.json]
Then:
  python -m neurosim.fake_rhx --rec 021 --events localhost:50050
  python -m thalamus.task_controller --config configs/jester_replay.json --no-orchestration
'''
import os
import json
import argparse

from . import jester


def build(include_sc32, record_dir):
  names = jester.channel_names(include_sc32)
  return {
      'nodes': [
          {'name': 'INTAN', 'type': 'INTAN', 'Connected': False, 'Running': False,
           'Address': '127.0.0.1', 'Command Port': 5000, 'Waveform Port': 5001,
           'Metadata Node': '', 'Channels': names},
          {'name': 'TargetDecoder', 'type': 'ANALOG'},
          {'name': 'Decoder', 'type': 'ANALOG'},
          {'name': 'Storage', 'type': 'STORAGE2', 'Running': False,
           'Output File': os.path.join(record_dir, '%y%m%d', 'replay'),
           'Compress Analog': False, 'Compress Video': False,
           'Sources': [{'Node': n, 'Time Series': True, 'Image': False, 'Motion': False,
                        'Text': True} for n in ('INTAN', 'TargetDecoder', 'Decoder')],
           'Files': [], 'Metadata': [], 'Simple Copy': False},
      ],
  }


if __name__ == '__main__':
  p = argparse.ArgumentParser()
  p.add_argument('--no-sc32', action='store_true')
  p.add_argument('--record-dir', default=os.path.join(jester.CACHE_DIR, 'recordings'))
  p.add_argument('--out', default='configs/jester_replay.json')
  a = p.parse_args()
  cfg = build(not a.no_sc32, a.record_dir)
  with open(a.out, 'w') as fh:
    json.dump(cfg, fh, indent=2)
  print('wrote %s (%d INTAN channels)' % (a.out, len(cfg['nodes'][0]['Channels'])))
