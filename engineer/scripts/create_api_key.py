#!/usr/bin/env python3
"""
Create a new API key for a tenant. Prints the raw key exactly once --
it is never stored in plaintext (see app/api/auth.py), so if it's lost
there is no recovery, only issuing a new one.

Usage:
    python3 scripts/create_api_key.py "Acme Immigration Law LLP"
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api import auth
from app.db import repository as repo


def main():
    if len(sys.argv) != 2:
        print("usage: python3 scripts/create_api_key.py <owner label>", file=sys.stderr)
        sys.exit(1)
    owner_label = sys.argv[1]
    raw_key, key_hash = auth.generate_api_key()
    with repo.get_conn() as conn:
        key_id = repo.create_api_key(conn, owner_label, key_hash)
    print(f"Created API key for '{owner_label}' (id {key_id})")
    print()
    print(f"  {raw_key}")
    print()
    print("Save this now -- it is shown exactly once and cannot be recovered.")
    print('Use it as the X-API-Key header on every request, e.g.:')
    print(f'  curl -H "X-API-Key: {raw_key}" http://localhost:8000/piles/<id>/register')
    print()
    print("Default rate limit: 120 requests/minute (see app/db/schema.sql's")
    print("api_keys.rate_limit_per_minute). Adjust per-key directly in Postgres, e.g.:")
    print(f"  UPDATE api_keys SET rate_limit_per_minute = 300 WHERE id = '{key_id}';")


if __name__ == "__main__":
    main()
