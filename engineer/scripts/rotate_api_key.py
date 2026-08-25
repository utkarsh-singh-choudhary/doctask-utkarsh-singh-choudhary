#!/usr/bin/env python3
"""
#15: key rotation -- mints a replacement key with the same owner_label
and role as an existing one, then revokes the old key. Both steps run
inside one transaction (repo.get_conn() commits/rolls back atomically),
so a rotation can never leave a tenant with zero valid keys (the old
key survives if minting the new one fails) or two valid keys briefly
overlapping in a way this script didn't intend (the revoke and the
mint commit together).

Usage:
    python3 scripts/rotate_api_key.py <old_key_id>

Prints the new raw key exactly once, same as create_api_key.py. The old
key stops working the moment this script exits successfully -- any
client still using it gets the same 401 an already-revoked key always
produces.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api import auth
from app.db import repository as repo


def main():
    if len(sys.argv) != 2:
        print("usage: python3 scripts/rotate_api_key.py <old_key_id>", file=sys.stderr)
        sys.exit(1)
    old_key_id = sys.argv[1]

    with repo.get_conn() as conn:
        old_row = conn.execute(
            "SELECT owner_label, role, revoked_at FROM api_keys WHERE id = %s", (old_key_id,)
        ).fetchone()
        if not old_row:
            print(f"no API key found with id '{old_key_id}'", file=sys.stderr)
            sys.exit(1)
        if old_row["revoked_at"] is not None:
            print(f"key '{old_key_id}' is already revoked -- mint a fresh key with create_api_key.py instead", file=sys.stderr)
            sys.exit(1)

        raw_key, key_hash = auth.generate_api_key()
        new_key_id = repo.create_api_key(conn, old_row["owner_label"], key_hash, role=old_row["role"])
        revoked = repo.revoke_api_key(conn, old_key_id)
        assert revoked  # already checked revoked_at IS NULL above under the same transaction

    print(f"Rotated key for '{old_row['owner_label']}': {old_key_id} (revoked) -> {new_key_id} (active, role '{old_row['role']}')")
    print()
    print(f"  {raw_key}")
    print()
    print("Save this now -- it is shown exactly once and cannot be recovered.")
    print(f"The old key ({old_key_id}) stops working immediately.")


if __name__ == "__main__":
    main()
