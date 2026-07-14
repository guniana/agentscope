# -*- coding: utf-8 -*-
"""User authentication module for the AgentScope frontend.

Provides JWT-based user login, user account CRUD, and token verification
using only Python standard library (hmac, hashlib, json, secrets).

User accounts are stored in a JSON file (default: ``./data/user_accounts.json``).
A default user account is auto-created on first use with credentials
from environment variables ``USER_DEFAULT_USERNAME`` (default: ``user``)
and ``USER_DEFAULT_PASSWORD`` (default: ``user123``).

Token format: ``base64url(header).base64url(payload).base64url(signature)``
where signature = HMAC-SHA256(secret, header + "." + payload).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)

# --- Constants ---

_TOKEN_TTL = 7 * 24 * 3600  # 7 days
_TOKEN_ALG = "HS256"
_DEFAULT_STORE_PATH = os.path.join(
    os.environ.get("OPENCODE_DATA_DIR", "./data"),
    "user_accounts.json",
)


def _b64url_encode(data: bytes) -> str:
    """Base64url encode without padding."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(s: str) -> bytes:
    """Base64url decode, adding padding if needed."""
    padded = s + "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(padded)


def _hash_password(password: str, salt: str = "") -> str:
    """Hash a password with salt using PBKDF2-HMAC-SHA256.

    Returns ``salt$hash`` format. If salt is empty, a random one is generated.
    """
    if not salt:
        salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100000)
    return f"{salt}${dk.hex()}"


def _verify_password(password: str, stored: str) -> bool:
    """Verify a password against the stored ``salt$hash`` format."""
    try:
        salt, hash_hex = stored.split("$", 1)
    except ValueError:
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100000)
    return hmac.compare_digest(dk.hex(), hash_hex)


class UserAccountStore:
    """Thread-safe JSON file-based user account storage."""

    def __init__(self, store_path: str = "") -> None:
        self._path = store_path or _DEFAULT_STORE_PATH
        self._lock = threading.Lock()
        self._accounts: list[dict[str, Any]] = []
        self._load()
        self._ensure_default()

    def _load(self) -> None:
        """Load accounts from JSON file."""
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                data = json.load(f)
                self._accounts = data.get("accounts", [])
        except FileNotFoundError:
            self._accounts = []
        except (json.JSONDecodeError, OSError):
            logger.warning("Failed to load user accounts from %s", self._path)
            self._accounts = []

    def _save(self) -> None:
        """Save accounts to JSON file."""
        os.makedirs(os.path.dirname(self._path) or ".", exist_ok=True)
        with open(self._path, "w", encoding="utf-8") as f:
            json.dump({"accounts": self._accounts}, f, ensure_ascii=False, indent=2)

    def _ensure_default(self) -> None:
        """Create a default user if no accounts exist."""
        if self._accounts:
            return
        username = os.environ.get("USER_DEFAULT_USERNAME", "user")
        password = os.environ.get("USER_DEFAULT_PASSWORD", "user123")
        self.create_account(username, password, role="user")
        logger.info("Created default user account: %s", username)

    def list_accounts(self) -> list[dict[str, Any]]:
        """Return all accounts (without password hashes)."""
        with self._lock:
            return [
                {k: v for k, v in acc.items() if k != "password"}
                for acc in self._accounts
            ]

    def get_account(self, account_id: str) -> dict[str, Any] | None:
        """Get a single account by ID (without password hash)."""
        with self._lock:
            for acc in self._accounts:
                if acc["id"] == account_id:
                    return {k: v for k, v in acc.items() if k != "password"}
        return None

    def find_by_username(self, username: str) -> dict[str, Any] | None:
        """Find an account by username (with password hash for verification)."""
        with self._lock:
            for acc in self._accounts:
                if acc["username"] == username:
                    return dict(acc)
        return None

    def create_account(
        self,
        username: str,
        password: str,
        role: str = "user",
        display_name: str = "",
    ) -> dict[str, Any]:
        """Create a new user account. Raises ValueError if username exists."""
        with self._lock:
            for acc in self._accounts:
                if acc["username"] == username:
                    raise ValueError(f"username already exists: {username}")
            account = {
                "id": secrets.token_hex(8),
                "username": username,
                "password": _hash_password(password),
                "role": role,
                "display_name": display_name or username,
                "active": True,
                "created_at": int(time.time()),
                "updated_at": int(time.time()),
            }
            self._accounts.append(account)
            self._save()
            return {k: v for k, v in account.items() if k != "password"}

    def update_account(
        self,
        account_id: str,
        *,
        password: str | None = None,
        role: str | None = None,
        display_name: str | None = None,
        active: bool | None = None,
    ) -> dict[str, Any]:
        """Update a user account. Raises KeyError if not found."""
        with self._lock:
            for acc in self._accounts:
                if acc["id"] == account_id:
                    if password is not None:
                        acc["password"] = _hash_password(password)
                    if role is not None:
                        acc["role"] = role
                    if display_name is not None:
                        acc["display_name"] = display_name
                    if active is not None:
                        acc["active"] = active
                    acc["updated_at"] = int(time.time())
                    self._save()
                    return {k: v for k, v in acc.items() if k != "password"}
        raise KeyError(f"account not found: {account_id}")

    def delete_account(self, account_id: str) -> bool:
        """Delete a user account. Returns True if deleted."""
        with self._lock:
            before = len(self._accounts)
            self._accounts = [a for a in self._accounts if a["id"] != account_id]
            if len(self._accounts) < before:
                self._save()
                return True
        return False

    def verify(self, username: str, password: str) -> dict[str, Any] | None:
        """Verify credentials and return account (without hash) if valid.

        Also checks the ``active`` flag — disabled accounts cannot log in.
        """
        acc = self.find_by_username(username)
        if acc is None:
            return None
        if not acc.get("active", True):
            return None
        if not _verify_password(password, acc.get("password", "")):
            return None
        return {k: v for k, v in acc.items() if k != "password"}


class UserAuthToken:
    """JWT-like token creation and verification using HMAC-SHA256.

    Uses a separate secret from the admin token so that admin and user
    tokens cannot be interchanged.
    """

    def __init__(self, secret: str = "") -> None:
        self._secret = secret or os.environ.get(
            "USER_JWT_SECRET",
            "agentscope-user-secret-change-me",
        )

    def create(self, account: dict[str, Any]) -> str:
        """Create a signed token for the given user account."""
        header = {"alg": _TOKEN_ALG, "typ": "JWT"}
        now = int(time.time())
        payload = {
            "sub": account["id"],
            "username": account["username"],
            "role": account.get("role", "user"),
            "display_name": account.get("display_name", ""),
            "iat": now,
            "exp": now + _TOKEN_TTL,
        }
        h = _b64url_encode(json.dumps(header, separators=(",", ":")).encode())
        p = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode())
        sig = hmac.new(
            self._secret.encode("utf-8"),
            f"{h}.{p}".encode("utf-8"),
            hashlib.sha256,
        ).digest()
        s = _b64url_encode(sig)
        return f"{h}.{p}.{s}"

    def verify(self, token: str) -> dict[str, Any] | None:
        """Verify a token and return the payload, or None if invalid."""
        try:
            parts = token.split(".")
            if len(parts) != 3:
                return None
            h, p, s = parts
            expected_sig = hmac.new(
                self._secret.encode("utf-8"),
                f"{h}.{p}".encode("utf-8"),
                hashlib.sha256,
            ).digest()
            provided_sig = _b64url_decode(s)
            if not hmac.compare_digest(expected_sig, provided_sig):
                return None
            payload = json.loads(_b64url_decode(p))
            if payload.get("exp", 0) < int(time.time()):
                return None
            return payload
        except Exception:
            return None

    def extract_from_request(self, request: Any) -> dict[str, Any] | None:
        """Extract and verify token from an Authorization header.

        Accepts ``Bearer <token>`` format.
        """
        auth_header = ""
        if hasattr(request, "headers"):
            auth_header = request.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            return None
        token = auth_header[7:]
        return self.verify(token)


# Module-level singleton instances (lazily initialized)
_store: UserAccountStore | None = None
_token: UserAuthToken | None = None
_init_lock = threading.Lock()


def get_user_account_store() -> UserAccountStore:
    """Get the singleton UserAccountStore."""
    global _store
    if _store is None:
        with _init_lock:
            if _store is None:
                _store = UserAccountStore()
    return _store


def get_user_token_manager() -> UserAuthToken:
    """Get the singleton UserAuthToken."""
    global _token
    if _token is None:
        with _init_lock:
            if _token is None:
                _token = UserAuthToken()
    return _token
