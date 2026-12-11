"""最小连通性验证：能不能对这个 app 发一次 /api/v1/health。"""

import os
import sys
from pathlib import Path

TEST_DIR = Path(__file__).resolve().parents[0]
BACKEND_DIR = TEST_DIR.parent / "backend"
sys.path.insert(0, str(TEST_DIR / "support"))
sys.path.insert(0, str(BACKEND_DIR))
os.environ.setdefault("DB_PATH", str(Path(os.environ.get("TEMP", ".")) / "zf_probe_health.db"))

from asgi_driver import call  # noqa: E402

from app.main import app  # noqa: E402

resp = call(app, "GET", "/api/v1/health")
print("status:", resp.status)
print("headers:", resp.headers)
print("body:", resp.body[:300])
print("json:", resp.json)