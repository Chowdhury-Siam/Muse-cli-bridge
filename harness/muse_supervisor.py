#!/usr/bin/env python3
"""Opt-in local Git update supervisor; never fetches code from a different remote.
Tests candidates in a temporary Git worktree, then uses a fast-forward merge.
The existing launcher owns the interpreter, auth, environment and log file.
"""
import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error


ROOT = Path(__file__).resolve().parent.parent


def log(message):
    print(f"[muse-updater] {message}", flush=True)


def git(root, *args, timeout=120):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
    result = subprocess.run(["git", "-C", str(root), *args], env=env,
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"git {args[0]} failed ({result.returncode}): {result.stderr.strip()[:500]}")
    return result.stdout.strip()


def candidate(root, expected_url):
    if git(root, "remote", "get-url", "origin") != expected_url:
        raise RuntimeError("origin URL differs from the explicitly trusted repository")
    if git(root, "status", "--porcelain", "--untracked-files=no"):
        raise RuntimeError("tracked files changed; automatic update skipped")
    branch = git(root, "symbolic-ref", "--short", "HEAD")
    if git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}") != "origin/main":
        raise RuntimeError("current branch must track origin/main")
    old = git(root, "rev-parse", "HEAD")
    git(root, "fetch", "--no-tags", "origin", "main")
    new = git(root, "rev-parse", "FETCH_HEAD")
    if old == new:
        return None
    git(root, "merge-base", "--is-ancestor", old, new)
    return old, new, branch


def test_candidate(root, new):
    # Worktrees avoid extracting an arbitrary archive and do not touch live files.
    with tempfile.TemporaryDirectory(prefix="muse-candidate-") as tmp:
        tree = Path(tmp) / "checkout"
        git(root, "worktree", "add", "--detach", str(tree), new)
        try:
            env = dict(os.environ)
            for key in list(env):
                if key.startswith("MUSE_SHIM_") or key == "MUSE_STREAM_CMD":
                    env.pop(key)
            # Existing tests explicitly isolate Muse's state and use mocked transports.
            # Running code from a trusted repository still confers local execution rights.
            env["MUSE_NO_UPDATE_CHECK"] = "1"
            result = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-q"],
                                    cwd=tree, env=env, timeout=180, capture_output=True,
                                    text=True, encoding="utf-8", errors="replace")
            if result.returncode or "Ran 0 tests" in result.stderr or "Ran " not in result.stderr:
                raise RuntimeError("candidate regression tests failed or were not discovered")
            log(f"candidate {new[:10]} passed regression tests")
        finally:
            git(root, "worktree", "remove", "--force", str(tree))


class Supervisor:
    def __init__(self, root, port, wait, remote, interval=1800):
        self.root, self.port, self.wait, self.remote, self.interval = root, port, wait, remote, interval
        self.child = None
        self.key = ""
        self.instance = ""
        self.rejected = set()
        self.tested = set()

    def request(self, path, control=False):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}",
                                     data=b"" if control else None,
                                     headers={"X-Muse-Update-Key": self.key} if control else {})
        # Never proxy a localhost request or the private control header.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=5) as response:
            return json.load(response)

    def start(self):
        self.key, self.instance = secrets.token_hex(32), secrets.token_hex(16)
        env = dict(os.environ, MUSE_SHIM_UPDATE_KEY=self.key, MUSE_SHIM_INSTANCE=self.instance)
        self.child = subprocess.Popen([sys.executable, "-u", str(self.root / "harness/muse_shim.py"),
                                       "--host", "127.0.0.1", "--port", str(self.port), "--wait", str(self.wait)],
                                      cwd=self.root, env=env)
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline and self.child.poll() is None:
            try:
                if self.request("/health").get("instance") == self.instance:
                    return
            except (OSError, ValueError):
                pass
            time.sleep(.5)
        self.kill_child()
        raise RuntimeError("new bridge did not pass its local health check")

    def kill_child(self):
        if self.child is None or self.child.poll() is not None:
            return
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(self.child.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        else:
            self.child.terminate()
        try:
            self.child.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.child.kill()
            self.child.wait(timeout=5)

    def pause(self):
        return self.request("/internal/update-pause", True).get("ready") is True

    def resume(self):
        self.request("/internal/update-resume", True)

    def stop_paused(self):
        self.request("/internal/update-stop", True)
        self.child.wait(timeout=20)

    def update(self):
        info = candidate(self.root, self.remote)
        if not info:
            return True
        old, new, branch = info
        if new in self.rejected:
            return True
        try:
            if new not in self.tested:
                test_candidate(self.root, new)
                self.tested.add(new)
        except Exception:
            self.rejected.add(new)
            raise
        if not self.pause():
            log("update deferred: bridge is busy, has outstanding tools, or is not idle")
            return False
        changed = False
        try:
            # Recheck local conditions after testing and after pausing.
            if (git(self.root, "rev-parse", "HEAD") != old or
                git(self.root, "symbolic-ref", "--short", "HEAD") != branch or
                git(self.root, "status", "--porcelain", "--untracked-files=no")):
                raise RuntimeError("working tree changed during update; skipped")
            self.stop_paused()
            git(self.root, "merge", "--ff-only", new)
            changed = True
            self.start()
            log(f"updated {old[:10]} -> {new[:10]}")
            return True
        except Exception:
            self.rejected.add(new)
            if changed:
                self.kill_child()
                # Roll back only our own commit and never discard user changes.
                if (git(self.root, "rev-parse", "HEAD") != new or
                    git(self.root, "status", "--porcelain", "--untracked-files=no")):
                    raise RuntimeError("automatic rollback refused because files changed; manual recovery required")
                git(self.root, "reset", "--keep", old)
                log(f"rolled back to {old[:10]}")
            if self.child is None or self.child.poll() is not None:
                self.start()
            else:
                self.resume()
            raise

    def run(self):
        self.start()
        log(f"automatic update checks enabled (every {self.interval}s; trusted origin: {self.remote})")
        # Check at startup; if activation is deferred until idle, retry sooner.
        next_check = time.monotonic()
        try:
            while self.child.poll() is None:
                if time.monotonic() >= next_check:
                    delay = self.interval
                    try:
                        if not self.update():
                            delay = min(120, self.interval)
                    except Exception as exc:
                        log(str(exc))
                    next_check = time.monotonic() + delay
                time.sleep(2)
            return self.child.returncode or 1
        finally:
            self.kill_child()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trusted-remote", required=True, help="exact trusted origin URL (new commits execute local code)")
    parser.add_argument("--interval", type=int, default=1800)
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--wait", type=int, default=600)
    args = parser.parse_args()
    if args.interval < 60:
        parser.error("interval must be at least 60 seconds")
    return Supervisor(ROOT, args.port, args.wait, args.trusted_remote, args.interval).run()


if __name__ == "__main__":
    sys.exit(main())
