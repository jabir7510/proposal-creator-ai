#!/usr/bin/env python3
"""Create .env from .env.example with random development secrets. Never overwrites."""

import os
import re
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    target = ROOT / ".env"
    if target.exists():
        print(".env already exists; left unchanged")
        return 0
    text = (ROOT / ".env.example").read_text()
    text = re.sub(r"__generate:hex(\d+)__", lambda m: secrets.token_hex(int(m[1])), text)
    password = re.search(r"^POSTGRES_PASSWORD=(.+)$", text, re.M)
    if password is None:
        raise SystemExit(".env.example is missing POSTGRES_PASSWORD")
    text = text.replace("${POSTGRES_PASSWORD}", password[1])
    with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as fh:
        fh.write(text)
    print("Created .env (mode 600)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
