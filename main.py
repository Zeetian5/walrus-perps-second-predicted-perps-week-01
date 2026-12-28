#!/usr/bin/env python3
"""Entrypoint for the make.fun runner.

Copies the bind-by-receipt file PREDICTED.json (repo root) to
/output/PREDICTED.json and prints it, so the scorer can verify that
this submission controls the predicted.gg agent named inside.
"""
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> None:
    src = ROOT / "PREDICTED.json"
    dst = Path("/output/PREDICTED.json")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    print(dst.read_text())


if __name__ == "__main__":
    main()
