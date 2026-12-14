from pathlib import Path
import sys

root = Path(__file__).resolve().parent
sys.path[:0] = [str(root / "vendor"), str(root)]
from main import main

main()
