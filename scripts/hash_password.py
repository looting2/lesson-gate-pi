"""Print a PARENT_PASSWORD_HASH value:  .venv/bin/python scripts/hash_password.py"""
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import hash_password  # noqa: E402

print("PARENT_PASSWORD_HASH=" + hash_password(getpass.getpass("New parent password: ")))
