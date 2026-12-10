"""Integration tests. The API key every test client sends (the settings fixture trusts it)."""

from infraguard.api.auth import hash_key

API_KEY = "ig_tests_not-a-real-key"
API_KEY_ENTRY = {"name": "tests", "hash": hash_key(API_KEY), "scopes": ["read"]}
API_HEADERS = {"X-API-Key": API_KEY}
