"""Encrypted, caller-keyed Firebase Realtime Database backups.

No backup bytes or encryption keys are written to Firebase. Only job metadata and
progress checkpoints are persisted. The caller is responsible for securely keeping
backup bytes and the Fernet key.
"""
import asyncio
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Iterable

from cryptography.fernet import Fernet, InvalidToken

from database.firebase import FirebaseStore

store = FirebaseStore()
_FORMAT = "mf-auto-filter-backup-v1"
_RESERVED = {"backup_jobs", "scheduled_tasks"}


class BackupError(ValueError):
    """Base error for backup validation and operation failures."""


class BackupFormatError(BackupError):
    """Backup bytes could not be authenticated or are malformed/unsupported."""


class BackupOverwriteError(BackupError):
    """Restore would replace existing data without explicit confirmation."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _fernet(key: bytes | str) -> Fernet:
    try:
        raw = key.encode("ascii") if isinstance(key, str) else key
        return Fernet(raw)
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise BackupError("A valid Fernet key must be supplied at call time") from exc


def _paths(paths: Iterable[str]) -> list[str]:
    if isinstance(paths, (str, bytes)):
        raise BackupError("paths must be an iterable of explicit Firebase paths")
    result = []
    for path in paths:
        if not isinstance(path, str):
            raise BackupError("Firebase paths must be strings")
        normalized = path.strip("/")
        if not normalized or any(not part for part in normalized.split("/")):
            raise BackupError("Root and malformed Firebase paths are not allowed")
        if normalized.split("/", 1)[0] in _RESERVED:
            raise BackupError("Operational metadata paths cannot be backed up")
        if normalized not in result:
            result.append(normalized)
    if not result:
        raise BackupError("At least one Firebase path must be selected")
    return result


async def _job(job_id: str, **fields: Any) -> None:
    await store.update(f"backup_jobs/{job_id}", fields)


async def create_backup(paths: Iterable[str], key: bytes | str) -> bytes:
    """Read only the selected paths, encrypt a versioned JSON envelope and checkpoint job state."""
    selected = _paths(paths)
    cipher = _fernet(key)
    job_id = uuid.uuid4().hex
    await store.set(f"backup_jobs/{job_id}", {
        "status": "running", "paths": selected, "created_at": _now(),
        "checkpoint": {"completed": [], "total": len(selected)},
    })
    data = {}
    try:
        for path in selected:
            data[path] = await store.get(path)
            await _job(job_id, checkpoint={"completed": list(data), "total": len(selected)})
        payload = json.dumps({"format": _FORMAT, "created_at": _now(), "data": data},
                             ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        encrypted = cipher.encrypt(payload)
        await _job(job_id, status="completed", completed_at=_now(),
                   checkpoint={"completed": selected, "total": len(selected)})
        return encrypted
    except Exception as exc:
        await _job(job_id, status="failed", failed_at=_now(),
                   error_type=type(exc).__name__, checkpoint={"completed": list(data), "total": len(selected)})
        raise


def decrypt_backup(backup: bytes, key: bytes | str) -> dict:
    """Authenticate/decrypt backup bytes and validate their versioned structure."""
    try:
        plain = _fernet(key).decrypt(backup)
        envelope = json.loads(plain.decode("utf-8"))
    except (InvalidToken, UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
        raise BackupFormatError("Backup authentication or decoding failed") from exc
    if (not isinstance(envelope, dict) or envelope.get("format") != _FORMAT
            or not isinstance(envelope.get("data"), dict)):
        raise BackupFormatError("Unsupported or malformed backup envelope")
    normalized = {}
    try:
        for path, value in envelope["data"].items():
            valid = _paths([path])[0]
            if valid in normalized:
                raise BackupFormatError("Duplicate path in backup")
            normalized[valid] = value
    except BackupError as exc:
        raise BackupFormatError("Backup contains an invalid path") from exc
    if not normalized:
        raise BackupFormatError("Backup contains no data")
    return {"format": _FORMAT, "created_at": envelope.get("created_at"), "data": normalized}


def preview_backup(backup: bytes, key: bytes | str) -> dict:
    """Return a validated, read-only preview (paths and values) without writing Firebase."""
    envelope = decrypt_backup(backup, key)
    return {"format": envelope["format"], "created_at": envelope["created_at"],
            "paths": list(envelope["data"]), "data": envelope["data"]}


async def restore_backup(backup: bytes, key: bytes | str, *, confirm_overwrite: bool = False) -> dict:
    """Restore selected backup paths; existing data is refused unless explicitly confirmed.

    Replacements are performed path-by-path (Firebase RTDB offers no multi-path
    transaction). Callers should quiesce writers if they require a consistent snapshot.
    """
    envelope = decrypt_backup(backup, key)
    job_id = uuid.uuid4().hex
    paths = list(envelope["data"])
    await store.set(f"backup_jobs/{job_id}", {
        "status": "previewed", "operation": "restore", "paths": paths,
        "created_at": _now(), "checkpoint": {"completed": [], "total": len(paths)},
    })
    existing = []
    for path in paths:
        if await store.get(path) is not None:
            existing.append(path)
    if existing and not confirm_overwrite:
        await _job(job_id, status="refused", refused_at=_now(), existing_paths=existing)
        raise BackupOverwriteError("Restore would overwrite existing Firebase data; pass confirm_overwrite=True")
    await _job(job_id, status="running", started_at=_now())
    completed = []
    try:
        for path, value in envelope["data"].items():
            await store.set(path, value)
            completed.append(path)
            await _job(job_id, checkpoint={"completed": completed, "total": len(paths)})
        await _job(job_id, status="completed", completed_at=_now())
    except Exception as exc:
        await _job(job_id, status="failed", failed_at=_now(), error_type=type(exc).__name__,
                   checkpoint={"completed": completed, "total": len(paths)})
        raise
    return {"job_id": job_id, "restored_paths": completed, "overwritten_paths": existing}
