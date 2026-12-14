'''Set Thalamus node state from a script (no UI): e.g. start the INTAN node and STORAGE.

  python -m neurosim.thalamus_ctl INTAN Connected true
  python -m neurosim.thalamus_ctl INTAN Running true
  python -m neurosim.thalamus_ctl Storage Running true

Uses observable_bridge_write on the Python state server (default localhost:50051), the same
path the UI's toggles go through, so the C++ node sees an ordinary runtime change.
'''
import sys
import json
import argparse

import grpc

from thalamus import thalamus_pb2, thalamus_pb2_grpc


def set_node(target, node, key, value):
  with grpc.insecure_channel(target) as ch:
    grpc.channel_ready_future(ch).result(timeout=10)
    stub = thalamus_pb2_grpc.ThalamusStub(ch)
    addr = "$.nodes[?(@.name == '%s')]['%s']" % (node, key)
    tx = thalamus_pb2.ObservableTransaction(changes=[thalamus_pb2.ObservableChange(
        address=addr, value=json.dumps(value), action=thalamus_pb2.ObservableChange.Set)])
    stub.observable_bridge_write(tx)


if __name__ == '__main__':
  p = argparse.ArgumentParser()
  p.add_argument('node')
  p.add_argument('key')
  p.add_argument('value', help='JSON value, e.g. true / 5 / "text"')
  p.add_argument('--target', default='localhost:50051')
  a = p.parse_args()
  set_node(a.target, a.node, a.key, json.loads(a.value))
  print('set %s.%s = %s' % (a.node, a.key, a.value))
