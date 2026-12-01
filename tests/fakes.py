"""In-memory stand-ins for Firestore and auth, so endpoint tests run with no network and no database.

``fake_db()`` returns the real ``SafeFirestore`` guard around an in-memory client, so a write to a collection
that is not in ``WRITABLE_COLLECTIONS`` still fails exactly as it would in production.
"""

from __future__ import annotations

import itertools
from datetime import datetime, timezone
from typing import Any

from api.db import SafeFirestore

_ids = itertools.count(1)


class _Snap:
    def __init__(self, doc_id: str, data: dict[str, Any] | None, update_time: Any) -> None:
        self.id, self._data, self.update_time = doc_id, data, update_time
        self.exists = data is not None

    def to_dict(self) -> dict[str, Any] | None:
        return dict(self._data) if self._data is not None else None


class _Doc:
    def __init__(self, store: dict[str, dict[str, Any]], doc_id: str) -> None:
        self._store, self.id = store, doc_id

    def get(self, timeout: Any = None, **_: Any) -> _Snap:
        return _Snap(self.id, self._store.get(self.id), datetime.now(timezone.utc))

    def create(self, data: dict[str, Any], timeout: Any = None, **_: Any) -> None:
        if self.id in self._store:
            raise RuntimeError("exists")
        self._store[self.id] = dict(data)

    def set(self, data: dict[str, Any], merge: bool = False, timeout: Any = None, **_: Any) -> None:
        self._store[self.id] = {**self._store.get(self.id, {}), **data} if merge else dict(data)

    def update(self, data: dict[str, Any], option: Any = None, timeout: Any = None, **_: Any) -> None:
        self._store[self.id] = {**self._store[self.id], **data}

    def delete(self, option: Any = None, timeout: Any = None, **_: Any) -> None:
        self._store.pop(self.id, None)


class _Query:
    def __init__(self, store: dict[str, dict[str, Any]], filters: tuple[tuple[str, str, Any], ...] = ()) -> None:
        self._store, self._filters = store, filters

    def where(self, filter: Any = None, **_: Any) -> "_Query":  # noqa: A002 - Firestore's own keyword
        return _Query(self._store, (*self._filters, (filter.field_path, filter.op_string, filter.value)))

    def stream(self, timeout: Any = None, **_: Any) -> list[_Snap]:
        out = []
        for doc_id, data in list(self._store.items()):
            if all(op == "==" and data.get(field) == value for field, op, value in self._filters):
                out.append(_Snap(doc_id, data, None))
        return out


class _Collection(_Query):
    def __init__(self, store: dict[str, dict[str, Any]]) -> None:
        super().__init__(store)

    def document(self, doc_id: str | None = None) -> _Doc:
        return _Doc(self._store, doc_id or f"auto{next(_ids)}")


class FakeClient:
    project = "test"

    def __init__(self) -> None:
        self.data: dict[str, dict[str, dict[str, Any]]] = {}

    def collection(self, name: str) -> _Collection:
        return _Collection(self.data.setdefault(name, {}))

    def document(self, path: str) -> _Doc:
        name, doc_id = path.split("/", 1)
        return _Doc(self.data.setdefault(name, {}), doc_id)


def fake_db() -> tuple[SafeFirestore, FakeClient]:
    client = FakeClient()
    return SafeFirestore(client), client
