"""Local, opt-in Moments snapshots. Never remove posts just because the cache rolled over."""

import hashlib
import json
import os
import shutil
import stat
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from moments_media import file_hash

import account_scope


def _checksum(data):
    payload = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def _load(path, scope):
    if not os.path.lexists(path):
        return None
    account_scope.require_scope(path)
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("invalid_archive")
    saved = json.loads(path.read_text(encoding="utf-8"))
    checksum = saved.pop("archive_checksum", None) if isinstance(saved, dict) else None
    if (not checksum or checksum != _checksum(saved) or not isinstance(saved.get("archive"), dict)
            or saved["archive"].get("version") != 1):
        raise ValueError("invalid_archive")
    if saved["archive"]["scope"] != scope:
        raise ValueError("different_archive_scope")
    return saved


def _save(path, data):
    # The checksum detects damage and accidental edits, not hostile signatures.
    record = {**data, "archive_checksum": _checksum(data)}
    temp = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False,
                                prefix=".moments-", suffix=".json") as temp:
            json.dump(record, temp, ensure_ascii=False, indent=2)
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp.name, path)
    finally:
        if temp is not None:
            Path(temp.name).unlink(missing_ok=True)


@contextmanager
def updating(path, data, scope, mode):
    """Serialize local updates, commit only after the requested exports succeed."""
    if not path:
        yield None
        return
    scope = _checksum([scope, mode or "none"])
    lock = path.with_name(path.name + ".lock")
    lock.touch(mode=0o600, exist_ok=False)
    try:
        previous = _load(path, scope)
        yield previous
        data["archive"] = {"version": 1, "scope": scope}
        _save(path, data)
    finally:
        lock.unlink(missing_ok=True)


def merge(data, previous):
    """Refresh known rows within this scan. Preserve absent rows and label stale interaction data."""
    existing = {post["id"]: post for post in previous["moments"]} if previous else {}
    fresh = {post["id"]: post for post in data["moments"]}
    if len(fresh) != len(data["moments"]):
        raise ValueError("duplicate_moments")
    for key, post in fresh.items():
        old = existing.get(key)
        if not old:
            continue
        if old["author"]["id"] != post["author"]["id"]:
            raise ValueError("inconsistent_author")
        for field, count in (("likes", "like_count"), ("comments", "comment_count")):
            if (post["interaction_status"][field] in ("not_recorded", "partial") and not post[count]
                    and old["interaction_status"][field] != "not_recorded" and old[count]):
                post["interaction_status"][field] = "retained"
                post[count] = old[count]
                if data["include_interactions"]:
                    post[field] = old[field]
    retained = [dict(deepcopy(old), retained=True) for key, old in existing.items() if key not in fresh]
    data["moments"] = sorted([*fresh.values(), *retained], key=lambda post:
                             (-datetime.fromisoformat(post["published_at"]).timestamp(), post["id"]))
    data["scan_range"] = data["range"].copy()
    if previous:
        earlier, current = previous["range"], data["range"]

        def sort_time(value):
            return datetime.fromisoformat(value).timestamp()

        starts = (earlier["start"], current["start"])
        data["range"] = {
            "start": min(starts, key=sort_time) if all(starts) else None,
            "end_exclusive": max(earlier["end_exclusive"], current["end_exclusive"], key=sort_time),
        }
    data["count"] = data["total"] = len(data["moments"])
    return {slot["id"]: slot for post in existing.values() for slot in post["attachments"]}


def changes(data, previous):
    prior = {p["id"]: p for p in previous["moments"]} if previous else {}
    stats = {"added": 0, "updated": 0, "unchanged": 0, "retained": 0}
    delta = []
    for post in data["moments"]:
        old = prior.get(post["id"])
        if post.get("retained"):
            stats["retained"] += 1
        elif old and post == {k: v for k, v in old.items() if k != "retained"}:
            stats["unchanged"] += 1
        else:
            action = "updated" if old else "added"
            stats[action] += 1
            delta.append({"change": action, **post})
    data["sync"] = stats
    return {"schema_version": 1, "source": data["source"], "kind": "delta", "sync": stats,
            "scan_range": data["scan_range"], "count": len(delta), "moments": delta}


def persist_assets(data, root, paths, store, *, reuse=False):
    """Keep immutable, content-addressed copies. No user filename becomes a destination."""
    if not any(s["id"] in paths for post in data["moments"] for s in post["attachments"]):
        return
    store.mkdir(mode=0o700, exist_ok=True)
    account_scope.require_scope(store)
    if not reuse and any(store.iterdir()):
        raise FileExistsError
    for post in data["moments"]:
        for slot in post["attachments"]:
            relative = paths.get(slot["id"])
            if not relative:
                continue
            source = root / relative
            digest = file_hash(source)
            dest = store / (digest + source.suffix)
            if os.path.lexists(dest):
                account_scope.require_scope(dest)
                if not stat.S_ISREG(dest.lstat().st_mode) or file_hash(dest) != digest:
                    raise ValueError("asset_collision")
            else:
                fd = os.open(dest, os.O_CREAT | os.O_WRONLY | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
                try:
                    with os.fdopen(fd, "wb") as out, source.open("rb") as src:
                        shutil.copyfileobj(src, out, 1024 * 1024)
                except BaseException:
                    dest.unlink(missing_ok=True)
                    raise
            slot.update(file=dest.name, sha256=digest)
    data["assets_directory"] = store.name
