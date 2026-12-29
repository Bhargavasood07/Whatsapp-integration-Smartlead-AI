import os
import sys
from pathlib import Path

# Keep unit tests isolated from any local .env DATABASE_URL
os.environ["DATABASE_URL"] = ""

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))
