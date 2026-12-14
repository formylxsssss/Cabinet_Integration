"""Bootstrap the scope USB worker with this installation's private libraries."""

from pathlib import Path
import sys

root = Path(__file__).resolve().parent
sys.path[:0] = [str(root / "vendor"), str(root)]
from instrument_control.scope_process import worker_main

worker_main()
