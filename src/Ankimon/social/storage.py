# src/Ankimon/social/storage.py
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

_COL_AUTH_KEY = "ankimon_social_auth_v1"
_AUTH_FIELDS = ("user_id", "display_name", "tag_code", "bearer_token")
_CACHE_FIELDS = ("etag", "cached_state")
_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _get_anki_col() -> Any | None:
    try:
        from aqt import mw
    except Exception:
        return None
    if mw is None:
        return None
    return getattr(mw, "col", None)


class SocialStorage:
    """Persists synced auth in mw.col config and ephemeral cache in user_path."""

    def __init__(
        self,
        user_path: Path,
        base_url: str,
        *,
        col: Any | None = None,
    ) -> None:
        self.user_path = Path(user_path)
        self.legacy_path = self.user_path / "social_auth.json"
        self.cache_path = self.user_path / "social_cache.json"
        self.base_url = base_url.rstrip("/")
        self._col_override = col

    def _is_local_dev(self) -> bool:
        host = (urlparse(self.base_url).hostname or "").lower()
        return host in _LOCAL_HOSTS

    def _get_synced_col(self) -> Any | None:
        if self._is_local_dev():
            return None
        if self._col_override is not None:
            return self._col_override
        return _get_anki_col()

    @staticmethod
    def _load_json(path: Path, *, strict: bool = False) -> dict[str, Any]:
        if not path.exists():
            return {}
        try:
            raw_text = path.read_text(encoding="utf-8")
        except OSError:
            if strict:
                raise
            return {}
        try:
            raw = json.loads(raw_text)
            if isinstance(raw, dict):
                return raw
            raise ValueError(f"{path.name} root is not a JSON object")
        except (json.JSONDecodeError, ValueError):
            if strict:
                backup = path.with_name(f"{path.name}.corrupt-{int(time.time())}")
                try:
                    path.replace(backup)
                except OSError:
                    pass
                return {}
            return {}

    @staticmethod
    def _save_json(path: Path, data: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(path)

    @staticmethod
    def _read_col_profiles(col: Any) -> dict[str, Any]:
        try:
            raw = col.get_config(_COL_AUTH_KEY, default={})
        except Exception:
            return {}
        return dict(raw) if isinstance(raw, dict) else {}

    @staticmethod
    def _write_col_profiles(col: Any, profiles: dict[str, Any]) -> bool:
        try:
            if profiles:
                col.set_config(_COL_AUTH_KEY, profiles)
            else:
                col.remove_config(_COL_AUTH_KEY)
            return True
        except Exception:
            return False

    def _load_legacy_profiles(self, *, strict: bool = False) -> dict[str, Any]:
        root = self._load_json(self.legacy_path, strict=strict)
        profiles = root.get("profiles")
        return dict(profiles) if isinstance(profiles, dict) else {}

    def _save_legacy_profile(self, record: dict[str, Any]) -> None:
        profiles = self._load_legacy_profiles(strict=True)
        profiles[self.base_url] = record
        self._save_json(self.legacy_path, {"profiles": profiles})

    def _delete_legacy_profile(self) -> None:
        if not self.legacy_path.exists():
            return
        profiles = self._load_legacy_profiles()
        if self.base_url in profiles:
            del profiles[self.base_url]
            try:
                self._save_json(self.legacy_path, {"profiles": profiles})
            except OSError:
                pass

    def _load_auth_entry(self) -> dict[str, Any]:
        col = self._get_synced_col()
        if col is None:
            entry = self._load_legacy_profiles().get(self.base_url)
            return dict(entry) if isinstance(entry, dict) else {}

        synced = self._read_col_profiles(col)
        entry = synced.get(self.base_url)
        if isinstance(entry, dict) and isinstance(entry.get("bearer_token"), str) and entry["bearer_token"].strip():
            return dict(entry)

        # One-time migration from legacy user_files/social_auth.json into synced collection config
        legacy_entry = self._load_legacy_profiles().get(self.base_url)
        if isinstance(legacy_entry, dict):
            migrated = {k: legacy_entry[k] for k in _AUTH_FIELDS if k in legacy_entry}
            tok = migrated.get("bearer_token")
            if isinstance(tok, str) and tok.strip():
                synced[self.base_url] = migrated
                if self._write_col_profiles(col, synced):
                    self._delete_legacy_profile()
                return migrated

        return {}

    def _save_auth_entry(self, record: dict[str, Any]) -> None:
        clean = {k: record[k] for k in _AUTH_FIELDS if k in record}
        col = self._get_synced_col()
        if col is None:
            self._save_legacy_profile(clean)
            return

        profiles = self._read_col_profiles(col)
        profiles[self.base_url] = clean
        if self._write_col_profiles(col, profiles):
            self._delete_legacy_profile()
        else:
            # Collection temporarily unavailable; save locally so it migrates on next read
            self._save_legacy_profile(clean)

    def _load_cache_entry(self) -> dict[str, Any]:
        root = self._load_json(self.cache_path)
        profiles = root.get("profiles")
        if isinstance(profiles, dict):
            entry = profiles.get(self.base_url)
            if isinstance(entry, dict):
                return dict(entry)
        return {}

    def _save_cache_entry(self, entry: dict[str, Any]) -> None:
        root = self._load_json(self.cache_path, strict=True)
        profiles = root.get("profiles")
        if not isinstance(profiles, dict):
            profiles = {}
        profiles[self.base_url] = entry
        self._save_json(self.cache_path, {"profiles": profiles})

    def _delete_cache_entry(self) -> None:
        if not self.cache_path.exists():
            return
        root = self._load_json(self.cache_path)
        profiles = root.get("profiles")
        if isinstance(profiles, dict) and self.base_url in profiles:
            del profiles[self.base_url]
            try:
                self._save_json(self.cache_path, {"profiles": profiles})
            except OSError:
                pass

    def load(self) -> dict[str, Any]:
        return {**self._load_cache_entry(), **self._load_auth_entry()}

    def save(self, data: dict[str, Any]) -> None:
        auth_part = {k: data[k] for k in _AUTH_FIELDS if k in data}
        if auth_part:
            self._save_auth_entry(auth_part)
        cache_part = {k: data[k] for k in _CACHE_FIELDS if k in data}
        if cache_part:
            self._save_cache_entry(cache_part)

    def clear_auth(self) -> None:
        col = self._get_synced_col()
        if col is not None:
            profiles = self._read_col_profiles(col)
            if self.base_url in profiles:
                del profiles[self.base_url]
                self._write_col_profiles(col, profiles)
        self._delete_legacy_profile()
        self._delete_cache_entry()

    @property
    def bearer_token(self) -> str | None:
        tok = self._load_auth_entry().get("bearer_token")
        return tok if isinstance(tok, str) and tok.strip() else None

    @property
    def etag(self) -> str | None:
        tag = self._load_cache_entry().get("etag")
        return tag if isinstance(tag, str) and tag.strip() else None

    def save_registration(self, payload: dict[str, Any]) -> None:
        record = {
            "user_id": payload["user_id"],
            "display_name": payload["display_name"],
            "tag_code": payload["tag_code"],
            "bearer_token": payload["bearer_token"],
        }
        self._save_auth_entry(record)

    def save_state_cache(self, etag: str | None, state: dict[str, Any]) -> None:
        cache = self._load_cache_entry()
        if etag:
            cache["etag"] = etag
        cache["cached_state"] = state
        self._save_cache_entry(cache)

    def get_cached_state(self) -> dict[str, Any] | None:
        cached = self._load_cache_entry().get("cached_state")
        return cached if isinstance(cached, dict) else None
