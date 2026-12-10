# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT
"""Entry point of the standalone executable (see build_standalone.py)."""

import os
import sys

# The one-file bootloader points LD_LIBRARY_PATH at the libraries it unpacked, so that
# this process finds them. Programs started from here (claude, systemctl, journalctl,
# on_failure hooks) must see the caller's value instead; this process already has its
# libraries loaded.
if getattr(sys, "frozen", False):
    original = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
    if original is None:
        os.environ.pop("LD_LIBRARY_PATH", None)
    else:
        os.environ["LD_LIBRARY_PATH"] = original

from rouseabout.cli import main

if __name__ == "__main__":
    sys.exit(main())
