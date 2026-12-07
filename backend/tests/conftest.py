"""Pytest configuration: make the backend package importable and supply the
required runtime environment variables (no database is touched by these tests)."""
import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@127.0.0.1:5432/test")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ.setdefault("PROJECT_ID", "solo-blind-test")
os.environ.setdefault("JWT_SECRET", "unit-test-jwt-secret-at-least-32-characters")
os.environ.setdefault("SEED_DEMO", "false")
