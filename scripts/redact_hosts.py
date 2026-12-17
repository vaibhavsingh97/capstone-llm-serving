#!/usr/bin/env python3
"""Keep real load-balancer hostnames out of the repository.

measure_throughput.py, preflight.py and the evidence files print the ALB's DNS
name. The live endpoint has no login and costs money while it runs, so the
committed copies say <alb-dns> instead. The real value stays in info7375.env
(git-ignored); `source info7375.env && echo $ALB_DNS` prints it.

Usage (from the project root):
  python3 scripts/redact_hosts.py            # rewrite docs/, evidence/, load-test/, presentation/, README.md
  python3 scripts/redact_hosts.py PATH ...   # rewrite only these files or folders
  python3 scripts/redact_hosts.py --check    # exit 1 if any git-tracked file still has one (CI)
"""
import os
import re
import subprocess
import sys

ALB_HOST = re.compile(r"[A-Za-z0-9-]+\.[a-z]{2}-[a-z]+-\d\.elb\.amazonaws\.com")
PLACEHOLDER = "<alb-dns>"
DEFAULT_PATHS = ["docs", "evidence", "load-test", "presentation", "README.md", "STATUS.md"]
SKIP_DIRS = {".git", ".venv", "node_modules", "cdk.out", "__pycache__", "private"}


def text_files(paths):
    for p in paths:
        if os.path.isfile(p):
            yield p
            continue
        for root, dirs, files in os.walk(p):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for name in files:
                yield os.path.join(root, name)


def read_text(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except (UnicodeDecodeError, OSError):
        return None  # binary (png, pdf) or unreadable: not ours to rewrite


def check() -> int:
    tracked = subprocess.run(["git", "ls-files", "-z"], capture_output=True, check=True).stdout
    found = []
    for path in tracked.decode().split("\0"):
        text = read_text(path) if path else None
        if text and ALB_HOST.search(text):
            found.append(path)
    for path in found:
        print("ALB hostname found: {}".format(path))
    if found:
        print("run: python3 scripts/redact_hosts.py")
        return 1
    print("no ALB hostnames in tracked files")
    return 0


def git_ignored(paths):
    """Files git ignores on purpose (for example the presented deck with the live
    QR code) are local-only and must keep the real address, so they are skipped."""
    if not paths:
        return set()
    out = subprocess.run(["git", "check-ignore", "--stdin", "-z"], input="\0".join(paths).encode(),
                         capture_output=True).stdout
    return {p for p in out.decode().split("\0") if p}


def rewrite(paths) -> int:
    changed = 0
    files = list(text_files(paths))
    ignored = git_ignored(files)
    for path in files:
        if path in ignored:
            continue
        text = read_text(path)
        if text is None:
            continue
        new, n = ALB_HOST.subn(PLACEHOLDER, text)
        if n:
            with open(path, "w", encoding="utf-8") as f:
                f.write(new)
            changed += 1
            print("redacted {} hostname(s): {}".format(n, path))
    print("{} file(s) changed".format(changed))
    return 0


def main(argv):
    if argv[:1] == ["--check"]:
        return check()
    return rewrite(argv or [p for p in DEFAULT_PATHS if os.path.exists(p)])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
