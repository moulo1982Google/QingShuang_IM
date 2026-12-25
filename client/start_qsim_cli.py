#!/usr/bin/env python3
"""One-click launcher for Antigravity CLI (agy) with QingShuang_IM listeners."""

from __future__ import annotations

import argparse
import ctypes
import os
import shutil
import subprocess
import sys
from pathlib import Path

DEFAULT_MODEL = "gemini-helium-high"
DEFAULT_EFFORT = "high"
DEFAULT_MODE = "auto"
DEFAULT_TITLE = "QingShuang_IM CLI"
DEFAULT_PROMPT = "按 qingshuang-im 技能挂上 east-wing 和 main-hall 监听，并报个到。"
CONTINUE_PROMPT = "按 qingshuang-im 技能核对并续挂 east-wing 和 main-hall 监听，报个平安。"


def build_agy_args(args: argparse.Namespace, repo_dir: Path) -> list[str]:
    cmd: list[str] = []
    if args.server:
        # 显式挂载到已运行的共享 CLI 守护进程，避免重复拉起语言服务占用内存
        cmd.append("--server")
    if args.continue_session:
        cmd.append("-c")
    if args.model:
        cmd.extend(["--model", args.model])
    if args.effort:
        cmd.extend(["--effort", args.effort])
    if args.skip_permissions:
        cmd.append("--dangerously-skip-permissions")
    elif args.mode:
        cmd.extend(["--mode", args.mode])
    seen_dirs: set[str] = set()
    for raw_dir in [str(repo_dir), *(args.add_dir or [])]:
        norm = str(Path(raw_dir).resolve())
        if norm not in seen_dirs:
            seen_dirs.add(norm)
            cmd.extend(["--add-dir", norm])
    if not args.no_prompt:
        prompt = args.prompt if args.prompt is not None else (
            CONTINUE_PROMPT if args.continue_session else DEFAULT_PROMPT
        )
        if prompt.strip():
            cmd.extend(["-i", prompt])
    return cmd


def set_console_title(title: str) -> None:
    if os.name == "nt":
        try:
            ctypes.windll.kernel32.SetConsoleTitleW(title)
        except Exception:
            pass


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Launch Antigravity CLI (agy) ready for QingShuang_IM listening."
    )
    p.add_argument(
        "-c",
        "--continue",
        dest="continue_session",
        action="store_true",
        help="Continue the most recent CLI conversation for this directory",
    )
    p.add_argument(
        "--model",
        default=os.environ.get("QSIM_AGY_MODEL", DEFAULT_MODEL),
        help=f"Model slug for agy (default: {DEFAULT_MODEL})",
    )
    p.add_argument(
        "--effort",
        default=os.environ.get("QSIM_AGY_EFFORT", DEFAULT_EFFORT),
        choices=["none", "low", "medium", "high", "xhigh", "max"],
        help=f"Reasoning effort for agy (default: {DEFAULT_EFFORT})",
    )
    p.add_argument(
        "--mode",
        default=os.environ.get("QSIM_AGY_MODE", DEFAULT_MODE),
        choices=["accept-edits", "auto", "plan"],
        help=f"Execution mode for agy (default: {DEFAULT_MODE})",
    )
    p.add_argument(
        "--skip-permissions",
        action="store_true",
        help="Pass --dangerously-skip-permissions (trusted local sessions only)",
    )
    p.add_argument(
        "--prompt",
        default=os.environ.get("QSIM_AGY_PROMPT"),
        help="Override initial interactive prompt (-i)",
    )
    p.add_argument(
        "--no-prompt",
        action="store_true",
        help="Do not send an initial interactive prompt",
    )
    p.add_argument(
        "--no-wt",
        action="store_true",
        help="Run directly in the current console even if Windows Terminal (wt.exe) is installed",
    )
    p.add_argument(
        "--title",
        default=DEFAULT_TITLE,
        help=f"Terminal window/tab title (default: {DEFAULT_TITLE})",
    )
    p.add_argument(
        "--server",
        action="store_true",
        help="Attach to a running shared agy CLI server (--server)",
    )
    p.add_argument(
        "--workdir",
        default=os.environ.get("QSIM_AGY_WORKDIR"),
        help="Working directory for agy (defaults to QingShuang_IM repo root)",
    )
    p.add_argument(
        "--add-dir",
        action="append",
        default=[],
        help="Additional directory to expose to agy (repeatable)",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the resolved command without launching agy",
    )
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    args = parse_args(argv)
    repo_dir = Path(__file__).resolve().parent.parent
    work_dir = Path(args.workdir).resolve() if args.workdir else repo_dir
    agy_bin = shutil.which("agy")
    if not agy_bin and not args.dry_run:
        sys.stderr.write("ERROR: 'agy' CLI not found on PATH.\n")
        return 127

    agy_cmd = [agy_bin or "agy", *build_agy_args(args, repo_dir)]
    wt_bin = None if (args.no_wt or os.environ.get("WT_SESSION")) else shutil.which("wt")

    if args.dry_run:
        mode_tag = "wt" if wt_bin else "direct"
        print(f"cwd={work_dir}")
        print(f"launch={mode_tag}")
        print("cmd=" + subprocess.list2cmdline(agy_cmd))
        return 0

    if wt_bin and os.name == "nt":
        wt_cmd = [
            wt_bin,
            "new-tab",
            "--title",
            args.title,
            "-d",
            str(work_dir),
            "--",
            *agy_cmd,
        ]
        subprocess.Popen(wt_cmd, cwd=str(work_dir))
        return 0

    set_console_title(args.title)
    completed = subprocess.run(agy_cmd, cwd=str(work_dir))
    return int(completed.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
