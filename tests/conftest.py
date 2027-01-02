import os
import sys
import tempfile
from pathlib import Path

# Keep unit tests isolated from any local .env DATABASE_URL / provider credentials
os.environ["DATABASE_URL"] = ""
os.environ["LOCAL_DEMO_MODE"] = "false"
os.environ["EXCEL_LOCAL_FILE_PATH"] = str(Path(tempfile.gettempdir()) / "smartlead_unit_test_leads.xlsx")
os.environ["WHATSAPP_PROVIDER"] = "auto"
os.environ["OPENWA_API_KEY"] = ""
os.environ["OPENWA_SESSION_ID"] = ""
os.environ["OPENWA_WEBHOOK_SECRET"] = ""
os.environ["WHAPI_API_TOKEN"] = ""
os.environ["YCLOUD_API_KEY"] = ""
os.environ["YCLOUD_WEBHOOK_SECRET"] = ""

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))
