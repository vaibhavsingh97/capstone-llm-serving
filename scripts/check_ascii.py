"""Design Core rule: student-authored source and config files are ASCII.

  python3 scripts/check_ascii.py        (exit 1 and list offenders if any)

Runtime text (model answers, user input) may be any Unicode; this only
checks the files we wrote. Non-ASCII test strings use \\u escapes.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXTS = {".py", ".yml", ".yaml", ".sh", ".json", ".html", ".css", ".js", ".md", ".txt", ".csv", ".ini", ".cfg"}
NAMES = {"Dockerfile", ".gitignore", ".dockerignore"}
SKIP_DIRS = {".venv", "cdk.out", "__pycache__", ".pytest_cache", "evidence", "node_modules", "dist", ".git"}


def main():
    bad = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            if name == "cdk.context.json":
                continue
            if os.path.splitext(name)[1] in EXTS or name in NAMES:
                path = os.path.join(dirpath, name)
                with open(path, "rb") as f:
                    for n, line in enumerate(f, 1):
                        if any(b > 127 for b in line):
                            bad.append("{}:{}".format(os.path.relpath(path, ROOT), n))
                            break
    if bad:
        print("Non-ASCII found in:\n  " + "\n  ".join(bad))
        return 1
    print("ASCII check passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
