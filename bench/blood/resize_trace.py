"""Repeat the review colour comparison; save the raw PTY output per process.

  python3 -B bench/blood/resize_trace.py OUTPUT [--runs 30]

OUTPUT must be a new directory below TMPDIR. Each numbered directory holds
the resized app and each fresh reference, with byte offsets for size changes.
"""
import argparse
import gzip
import json
import os
from pathlib import Path
import time

import e2e


class Recorded(e2e.App):
    instances = []

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.p.keep_raw = True
        self.sizes = [(0, *self.size)]
        self.instances.append(self)

    def resize(self, cols, rows):
        self.sizes.append((len(self.p.raw), cols, rows))
        super().resize(cols, rows)


def capture(app, folder):
    folder.mkdir()
    Recorded.instances.clear()
    load = os.getloadavg()
    started = time.time()
    result = e2e.run_check(app, "review-resize-colours", False)
    result.update(app=app, started=started, load_before=load, load_after=os.getloadavg(), screens=[])
    for i, a in enumerate(Recorded.instances):
        path = folder / f"{i:02d}.pty.gz"
        path.write_bytes(gzip.compress(a.p.raw, compresslevel=1))
        result["screens"].append(dict(file=path.name, sizes=a.sizes, keys=a.log, bytes=len(a.p.raw)))
    if not result["screens"] or any(not s["bytes"] for s in result["screens"]):
        result["reason"] = result["reason"] or "missing PTY output"
    (folder / "result.json").write_text(json.dumps(result, indent=2, default=str))
    print(folder.name, f"load={load[0]:.2f}", result["reason"] or "PASS", flush=True)
    return not result["reason"]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path)
    p.add_argument("--runs", type=int, default=30)
    args = p.parse_args()
    root = args.output.resolve()
    if not root.is_relative_to(Path(os.environ["TMPDIR"]).resolve()) or args.runs < 1:
        p.error("choose a new output directory in TMPDIR and at least one run")
    root.mkdir()
    e2e.App = Recorded
    e2e.fixtures.build(e2e.CHECKS["review-resize-colours"]["fixture"])
    failures = 0
    for i in range(args.runs):
        for app in ("blood", "blood-helper"):
            failures += not capture(app, root / f"{i + 1:02d}-{app}")
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())