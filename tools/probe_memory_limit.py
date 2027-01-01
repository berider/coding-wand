#!/usr/bin/env python3
"""The Bot's memory limits against the real kernel, at a twentieth of the size: a transient
systemd user service with the limits given, in it a process in a session of its own that
takes 200 MiB and keeps all of it in use, a bystander in another session, and this script
looking at the cgroup every 5 s from inside it, as the Bot would.

  .venv/bin/python tools/probe_memory_limit.py [--max MiB] [--swap MiB] [--high MiB] [--take MiB] [--seconds N]

  --max 64 --swap 32     the unit as deployed, small: a hard limit on memory and one on swap
  --high 64 --swap 32    a throttle limit (MemoryHigh) instead, on a machine whose swap is full
  --high 64              the same with swap to spare

Prints every look: when it came (a look that comes late is the watcher itself being held),
the cgroup's limit counters, `full avg10` of memory.pressure, memory and swap. Passes when the
kernel's OOM killer ended the hungry process, and not the bystander, within `--seconds`.

What to expect: `--max 64 --swap 32`: killed by the kernel within seconds, the bystander and
this script untouched. `--high 64 --swap 32`: nothing is killed; memory pressure stays high and
the looks of this script come tens of seconds late instead of every 5 s (why the Bot does not
watch and kill by itself). `--high 64`: nothing is killed, the process runs on slowly out of swap.

Needs a systemd user manager with the memory controller (`systemd-run --user`); uses up to
`--take` MiB of swap while it runs. No model, no network, nothing of the Bot's is touched.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

LOOK_SECONDS = 5.0

HOG = """
import sys, time
take, step = int(sys.argv[1]) << 20, 4 << 20
held = []
while len(held) * step < take:
    block = bytearray(step)
    for at in range(0, step, 4096):
        block[at] = 1
    held.append(block)
while True:                      # keep all of it in use: pages swapped out are wanted back
    for block in held:
        for at in range(0, step, 4096):
            block[at] = (block[at] + 1) % 256
    time.sleep(0.01)
"""


def inside(take: int, seconds: float) -> int:
    name = next(line[3:].strip() for line in Path("/proc/self/cgroup").read_text().splitlines() if line.startswith("0::"))
    cgroup = Path("/sys/fs/cgroup") / name.lstrip("/")

    missing = [file for file in ("memory.events", "memory.pressure", "memory.max", "memory.swap.max", "memory.swap.current")
               if not (cgroup / file).is_file()]
    if missing:
        print(f"cannot run here: {cgroup} has no {', '.join(missing)} (the user manager needs the memory controller, "
              "the kernel pressure information and swap accounting)")
        return 2

    def read(file: str) -> str:
        return (cgroup / file).read_text().strip()

    def limit(file: str) -> str:
        value = read(file)
        return value if value == "max" else f"{int(value) >> 20} MiB"

    def events() -> dict[str, int]:
        return {key: int(value) for key, value in (line.split() for line in read("memory.events").splitlines())}

    def pressure() -> str:
        full = next(line for line in read("memory.pressure").splitlines() if line.startswith("full "))
        return next(word[6:] for word in full.split() if word.startswith("avg10="))

    print(f"cgroup {cgroup.name}: memory.high {limit('memory.high')}, memory.max {limit('memory.max')}, "
          f"memory.swap.max {limit('memory.swap.max')}")
    bystander = subprocess.Popen(["sleep", "600"], start_new_session=True)
    hog = subprocess.Popen([sys.executable, "-c", HOG, str(take)], start_new_session=True)
    print(f"hungry process {hog.pid} (takes {take} MiB), bystander {bystander.pid}")
    started = time.monotonic()
    try:
        while time.monotonic() - started < seconds and hog.poll() is None:
            time.sleep(LOOK_SECONDS)
            counts = events()
            print(f"  {time.monotonic() - started:5.1f} s  at the limit {counts.get('high', 0) + counts.get('max', 0)} times  "
                  f"full avg10 {pressure()} %  memory {int(read('memory.current')) >> 20} MiB  "
                  f"swap {int(read('memory.swap.current')) >> 20} MiB", flush=True)
        took, kills = time.monotonic() - started, events().get("oom_kill", 0)
        if hog.poll() is None:
            print(f"FAIL: the hungry process was still running after {took:.0f} s; nothing ended it")
            return 1
        print(f"hungry process: exit status {hog.poll()} (-9 = killed) after {took:.0f} s; "
              f"killed by the kernel's OOM killer: {kills}; bystander alive: {bystander.poll() is None}")
        passed = hog.poll() == -9 and kills > 0 and bystander.poll() is None
        print("PASS" if passed else "FAIL")
        return 0 if passed else 1
    finally:
        for process in (hog, bystander):
            if process.poll() is None:
                process.kill()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--high", type=int, default=None, help="MemoryHigh of the transient unit, MiB (default: none)")
    parser.add_argument("--max", type=int, default=None, help="MemoryMax of the transient unit, MiB (default: four times --take)")
    parser.add_argument("--swap", type=int, default=None, help="MemorySwapMax of the transient unit, MiB (default: none)")
    parser.add_argument("--take", type=int, default=200, help="what the hungry process takes, MiB")
    parser.add_argument("--seconds", type=float, default=60.0, help="how long to watch")
    parser.add_argument("--inside", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.inside:
        return inside(args.take, args.seconds)
    command = ["systemd-run", "--user", "--wait", "--collect", "--pipe", "--quiet",
               "--unit", f"zcb-memory-limit-probe-{os.getpid()}.service",
               *(["-p", f"MemoryHigh={args.high}M"] if args.high is not None else []),
               "-p", f"MemoryMax={args.max if args.max is not None else args.take * 4}M",
               *(["-p", f"MemorySwapMax={args.swap}M"] if args.swap is not None else []),
               "-p", "OOMPolicy=continue",
               "--setenv", "PYTHONUNBUFFERED=1",
               sys.executable, str(Path(__file__).resolve()), "--inside", "--take", str(args.take),
               "--seconds", str(args.seconds)]
    return subprocess.run(command, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
