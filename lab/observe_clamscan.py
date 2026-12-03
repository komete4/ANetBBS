#!/usr/bin/env python3
"""Observer only: execute stock clamscan with all arguments and exact results."""
import json
import os
import subprocess
import sys
import time

binary = os.environ['PR55_REAL_CLAMSCAN']
started = time.monotonic_ns()
process = subprocess.run([binary, *sys.argv[1:]], capture_output=True)
record = {'observer_pid': os.getpid(), 'binary': binary, 'argv': sys.argv[1:],
          'start_ns': started, 'end_ns': time.monotonic_ns(), 'returncode': process.returncode,
          'stdout': process.stdout.decode('utf-8', errors='replace'),
          'stderr': process.stderr.decode('utf-8', errors='replace')}
with open(os.environ['PR55_CLAMSCAN_TRACE'], 'a', encoding='utf-8') as stream:
    stream.write(json.dumps(record) + '\n')
sys.stdout.buffer.write(process.stdout)
sys.stderr.buffer.write(process.stderr)
sys.stdout.buffer.flush()
sys.stderr.buffer.flush()
# Preserve signals as signals, rather than translating them to an exit code.
if process.returncode < 0:
    import signal
    signal.signal(-process.returncode, signal.SIG_DFL)
    os.kill(os.getpid(), -process.returncode)
raise SystemExit(process.returncode)
