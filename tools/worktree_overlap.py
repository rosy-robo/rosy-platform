"""Open issues and PRs matching a new worktree's topic (docs/reference/git-workflow.md §3 step 1).

Printed on stderr only. No gh, offline or no auth: silent; it never refuses (portability, §5).
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path


def _gh(root: Path, args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(["gh", *args], cwd=root, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=5)


def hint(root: Path, branch: str) -> None:
    if not shutil.which("gh"):
        return
    topic = branch.split("/", 1)[-1].replace("-", " ")
    for kind in ("issue", "pr"):
        try:
            out = _gh(root, [kind, "list", "--search", topic, "--limit", "5", "--json", "number,title",
                             "--jq", '.[] | "#\\(.number) \\(.title)"'])
        except (OSError, subprocess.SubprocessError):
            return
        if out.returncode == 0 and out.stdout.strip():
            print(f"[worktrees] open {kind}s matching '{topic}'; take one over (adopt) instead of starting twice?\n"
                  + out.stdout.rstrip(), file=sys.stderr)
