"""Tiny persistent key/value cache (SQLite) for SPARQL results, embeddings and LLM calls."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Callable


class DiskCache:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)")
        self._lock = threading.Lock()

    @staticmethod
    def key(namespace: str, payload: Any) -> str:
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
        return namespace + ":" + hashlib.sha256(raw.encode()).hexdigest()

    def get(self, k: str) -> Any | None:
        with self._lock:
            row = self._conn.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return json.loads(row[0]) if row else None

    def set(self, k: str, v: Any) -> None:
        with self._lock:
            self._conn.execute("INSERT OR REPLACE INTO kv VALUES (?, ?)", (k, json.dumps(v, default=str)))
            self._conn.commit()

    def memo(self, namespace: str, payload: Any, fn: Callable[[], Any]) -> Any:
        k = self.key(namespace, payload)
        hit = self.get(k)
        if hit is not None:
            return hit
        value = fn()
        self.set(k, value)
        return value
