"""JSON-file backed store that stands in for ServiceNow and SharePoint during the POC."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any


class JsonStore:
    """Thread-safe JSON document with two collections: 'servicenow' and 'sharepoint'."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.RLock()
        self._data: dict[str, Any] = self._read()

    def _read(self) -> dict[str, Any]:
        if not self._path.exists():
            return {"servicenow": [], "sharepoint": []}
        with self._path.open(encoding="utf-8") as handle:
            return json.load(handle)

    def _write(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as handle:
            json.dump(self._data, handle, indent=2)
        os.replace(tmp, self._path)

    def collection(self, name: str) -> list[dict[str, Any]]:
        with self._lock:
            return self._data.setdefault(name, [])

    def replace_all(self, data: dict[str, Any]) -> None:
        with self._lock:
            self._data = data
            self._write()

    def save(self) -> None:
        with self._lock:
            self._write()
