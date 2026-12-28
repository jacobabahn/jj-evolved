"""Build local safety negatives from a clean, user-selected Git revision.

  python3 -B bench/blood/gap_faults.py REVISION NEW_FOLDER_UNDER_TMPDIR

Run gap_safety.py with BLOOD_BIN pointing at each printed binary. The first
must fail gap-abandon-current; the second must fail gap-new-bookmark.
"""
import argparse
import os
from pathlib import Path
import subprocess


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision")
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    out = args.out.resolve()
    if not out.is_relative_to(Path(os.environ["TMPDIR"]).resolve()):
        parser.error("choose a new folder in TMPDIR")
    revision = subprocess.check_output(["git", "rev-parse", "--verify", "--end-of-options", args.revision + "^{commit}"], text=True).strip()
    out.mkdir()
    for name, original, broken in (
        ("missing-guard", 'priv fn visible(id: str) -> str { "exactly($id & ::visible_heads(), 1)" }',
         'priv fn visible(id: str) -> str { id.clone() }'),
        ("missing-readback", '    check_write(root, prepared, marker)?\n}', '    jjevolved.model.Applied {}\n}'),
    ):
        target = out / name
        target.mkdir()
        archive = subprocess.check_output(["git", "archive", revision, "blood"])
        subprocess.run(["tar", "-x", "-C", str(target)], input=archive, check=True)
        src = target / "blood" / "repository" / "mutation.blood"
        text = src.read_text()
        if text.count(original) != 1:
            raise RuntimeError(f"{name} needs updating for {revision}")
        src.write_text(text.replace(original, broken))
        binary = target / "app"
        subprocess.run(["blood", "build", "-o", str(binary)], cwd=target / "blood", check=True)
        print(binary)


if __name__ == "__main__":
    main()