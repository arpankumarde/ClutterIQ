"""
Thin wrapper to keep backward compatibility.
All Gmail logic lives in gmail.py. This file forwards to it.
"""

from typing import Optional, List
import sys
from gmail import main as gmail_main


def main(argv: Optional[List[str]] = None) -> int:
    return gmail_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
