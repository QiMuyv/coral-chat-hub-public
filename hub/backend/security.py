"""Local role bearer-token handling.

Plaintext tokens exist only in data/tokens.local.json for the owner to copy.
The database and in-memory verifier retain only SHA-256 digests.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path

from .database import Database
from .util import atomic_write_text

ROLES = ("owner", "xiaoqi", "xiaoyu")


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class TokenService:
    def __init__(self, db: Database, tokens_file: Path):
        self.db = db
        self.tokens_file = Path(tokens_file)
        self._hashes: dict[str, str] = {}
        self._load_or_create()

    def _load_or_create(self) -> None:
        tokens: dict[str, str] = {}
        if self.tokens_file.is_file():
            try:
                loaded = json.loads(self.tokens_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    for role in ROLES:
                        val = loaded.get(role)
                        if isinstance(val, str) and len(val) >= 32:
                            tokens[role] = val
            except Exception:
                tokens = {}
        changed = False
        for role in ROLES:
            if role not in tokens:
                tokens[role] = secrets.token_urlsafe(40)
                changed = True
        if changed or not self.tokens_file.exists():
            # Restricted permissions where the OS honours chmod (POSIX); on
            # Windows the per-user profile ACL already limits access.
            atomic_write_text(self.tokens_file, json.dumps(tokens, ensure_ascii=False, indent=2) + "\n", mode=0o600)
        self._hashes = {role: _hash_token(tokens[role]) for role in ROLES}
        with self.db.transaction() as conn:
            for role, digest in self._hashes.items():
                conn.execute(
                    "INSERT INTO auth_tokens(role, token_hash) VALUES(?,?) "
                    "ON CONFLICT(role) DO UPDATE SET token_hash=excluded.token_hash",
                    (role, digest),
                )

    def authenticate(self, token: str | None) -> str | None:
        if not token or not isinstance(token, str):
            return None
        digest = _hash_token(token)
        for role, expected in self._hashes.items():
            if hmac.compare_digest(digest, expected):
                return role
        return None

    @property
    def hashes(self) -> dict[str, str]:
        return dict(self._hashes)
