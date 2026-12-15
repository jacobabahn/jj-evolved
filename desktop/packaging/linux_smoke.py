"""Launch each finished Linux package on a private Xvfb display."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time


def launch(jj, executable, *args):
    with tempfile.TemporaryDirectory(prefix="JJ Evolved home ") as tmp:
        home = Path(tmp)
        repo = home / "sample repo"
        # The app must find the service and jj relative to its executable.
        env = dict(os.environ, HOME=tmp, XDG_CONFIG_HOME=tmp, XDG_RUNTIME_DIR=tmp,
                   TMPDIR=tmp, PATH=tmp, JJ_CONFIG="", JJ_EVOLVED_DESKTOP_CONFIG=tmp,
                   JJ_EVOLVED_HELPER="off", JJ_USER="Desktop Test", JJ_EMAIL="test@example.com")
        env.pop("WAYLAND_DISPLAY", None)
        subprocess.run([jj, "git", "init", repo], cwd=tmp, env=env, check=True, timeout=30)
        app = subprocess.Popen([executable, *args, "--repo", repo], cwd=tmp, env=env, start_new_session=True)
        try:
            # The desktop remembers a workspace only after the service has opened it.
            prefs = home / "preferences.json"
            deadline = time.monotonic() + 45
            while not prefs.exists():
                if app.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError(f"{executable} did not open the repository (exit: {app.returncode})")
                time.sleep(0.1)
            if json.loads(prefs.read_bytes())["recent"][0] != str(repo):
                raise RuntimeError(f"{executable} opened the wrong workspace")
            subprocess.run(["xdotool", "search", "--sync", "--onlyvisible", "--class", "^jj-evolved-desktop$",
                            "windowfocus", "--sync", "key", "q"], check=True, timeout=15)
            if app.wait(timeout=15) != 0:
                raise RuntimeError(f"{executable} exited with {app.returncode}")
            print(f"Opened {repo.name} and quit: {executable}", flush=True)
        finally:
            if app.poll() is None:
                os.killpg(app.pid, signal.SIGKILL)
                app.wait()


if __name__ == "__main__":
    jj, portable, deb, image = map(Path, sys.argv[1:])
    with tempfile.TemporaryDirectory(prefix="JJ Evolved packages ") as tmp:
        root = Path(tmp)
        subprocess.run(["tar", "-xzf", portable, "-C", root], check=True)
        launch(jj, root / "jj-evolved-desktop/jj-evolved-desktop")
        subprocess.run(["dpkg-deb", "--extract", deb, root], check=True)
        launch(jj, root / "usr/bin/jj-evolved-desktop")
        # CI runners don't need /dev/fuse or permission to mount filesystems.
        launch(jj, image, "--appimage-extract-and-run")
