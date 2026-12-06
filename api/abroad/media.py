"""Public campus images in Firebase Storage (contract: docs/api-reference.md -> "Abroad universities").

Same bucket as the Java backend (env ``BUCKET_NAME``; override with ``ABROAD_MEDIA_BUCKET``). Objects go to
``abroad/universities/{slug}/{uuid}.{ext}`` with a public-read ACL, and are served from
``https://storage.googleapis.com/{bucket}/{path}`` - the same style Java uses for ``colleges/{id}/...`` media.
These are public marketing images (unlike the private MBA application documents in ``api/mba/doc_store.py``).

Credentials come from the Firestore service account (``FIREBASE_CONFIG`` / ``FIREBASE_CREDENTIALS_PATH``).
Without a bucket or credentials the upload endpoint answers 503; nothing is touched at import time.
"""

from __future__ import annotations

import logging
import os
import threading
import uuid
from typing import Any

from fastapi import HTTPException

from api.db.firebase import DB_TIMEOUT, DatabaseConfigError, _load_service_account

log = logging.getLogger(__name__)

PREFIX = "abroad/universities"
MAX_BYTES = 3 * 1024 * 1024
CACHE_CONTROL = "public, max-age=31536000, immutable"  # every object name is a fresh uuid
# content type -> extension; detected from magic bytes, never from the client's header or file name.
TYPES = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}


def sniff(head: bytes) -> str | None:
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def bucket_name() -> str | None:
    name = (os.getenv("ABROAD_MEDIA_BUCKET") or os.getenv("BUCKET_NAME") or "").strip()
    return name or None


def enabled() -> bool:
    return bool(bucket_name()) and bool(os.getenv("FIREBASE_CONFIG") or os.getenv("FIREBASE_CREDENTIALS_PATH"))


def object_path(slug: str, ext: str) -> str:
    return f"{PREFIX}/{slug}/{uuid.uuid4().hex}.{ext}"


def public_url(path: str) -> str:
    return f"https://storage.googleapis.com/{bucket_name()}/{path}"


_lock = threading.Lock()
_bucket_cache: tuple[str, Any] | None = None


def _bucket() -> Any:
    global _bucket_cache
    name = bucket_name()
    if not enabled() or not name:
        raise HTTPException(503, "Image upload is not configured.")
    with _lock:
        if _bucket_cache is not None and _bucket_cache[0] == name:
            return _bucket_cache[1]
        try:
            from google.cloud import storage
            from google.oauth2 import service_account

            info = _load_service_account()
            creds = service_account.Credentials.from_service_account_info(info)
            bucket = storage.Client(project=info["project_id"], credentials=creds).bucket(name)
        except (DatabaseConfigError, ValueError, KeyError) as error:
            log.error("Abroad media storage misconfigured: %s", error)
            raise HTTPException(503, "Image upload is not configured.") from error
        _bucket_cache = (name, bucket)
        return bucket


# Storage calls, isolated so checks can replace them with fakes.
def put_public(path: str, data: bytes, content_type: str) -> str:
    """Upload ``data`` as a public-read object and return its public URL."""
    if not path.startswith(PREFIX + "/"):
        raise ValueError("abroad media must live under " + PREFIX)
    blob = _bucket().blob(path)
    blob.cache_control = CACHE_CONTROL
    blob.upload_from_string(data, content_type=content_type, predefined_acl="publicRead", timeout=DB_TIMEOUT * 6)
    return public_url(path)


def delete_prefix(slug: str) -> int:
    """Best effort: remove every object of one university (used by hard delete). Returns how many."""
    if not enabled():
        return 0
    bucket = _bucket()
    removed = 0
    for blob in bucket.client.list_blobs(bucket, prefix=f"{PREFIX}/{slug}/", timeout=DB_TIMEOUT):
        blob.delete(timeout=DB_TIMEOUT)
        removed += 1
    return removed
