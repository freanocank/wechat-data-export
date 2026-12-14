"""Match readable media only inside the selected account's Moments cache."""

import hashlib
import os
import re
import stat
from collections import Counter
from pathlib import Path

from media_selection import MIME, MediaSelection, media_suffix, stage_media
from received_files import read_local_bytes

import account_scope
import db

LABELS = {
    "resolved": "已匹配", "not_requested": "未选择", "no_reference": "缺少文件校验值",
    "no_match": "未找到可验证原件", "unavailable": "本机缓存不可用", "unknown": "类型未识别",
    "unlisted": "无媒体清单", "ambiguous": "手动映射不唯一", "size_limit": "文件过大",
    "incomplete": "文件不完整", "unreadable": "文件不可读", "missing": "手动文件缺失",
    "archive_missing": "归档副本缺失或损坏",
}


def _files(folder, depth=1):
    """Check every directory before listing. Avoid redirects and partial downloads."""
    if not folder.exists():
        return
    account_scope.require_scope(folder)
    if not folder.is_dir():
        return
    for path in folder.iterdir():
        if path.name.startswith(".") or path.suffix.lower() in (".tmp", ".part"):
            continue
        try:
            account_scope.require_scope(path)
            info = path.lstat()
            if stat.S_ISREG(info.st_mode):
                yield path
            elif depth and stat.S_ISDIR(info.st_mode):
                yield from _files(path, depth - 1)
        except FileNotFoundError:
            continue


def _cache_files(account, kinds):
    root = account / "cache"
    account_scope.require_scope(account)
    if not root.exists():
        return
    account_scope.require_scope(root)
    for month in root.iterdir():
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}", month.name):
            continue
        account_scope.require_scope(month)
        sns = month / "Sns"
        if not sns.exists():
            continue
        account_scope.require_scope(sns)
        for kind, folder in (("image", "Img"), ("video", "Video")):
            if kind in kinds:
                for path in _files(sns / folder):
                    yield kind, path


def _complete(data, suffix):
    if suffix == ".webp":
        return len(data) == int.from_bytes(data[4:8], "little") + 8
    if suffix == ".mp4":
        # Require complete top-level boxes, an index and actual media data.
        offset, boxes = 0, set()
        while offset + 8 <= len(data):
            size = int.from_bytes(data[offset:offset + 4], "big")
            tag = data[offset + 4:offset + 8]
            header = 8
            if size == 1:
                size = int.from_bytes(data[offset + 8:offset + 16], "big")
                header = 16
            elif size == 0:
                size = len(data) - offset
            if size < header or offset + size > len(data):
                return False
            if size > header:
                boxes.add(tag)
            offset += size
        return offset == len(data) and {b"moov", b"mdat"} <= boxes
    if suffix == ".webm":
        return b"\x1f\x43\xb6\x75" in data
    return data.endswith({".jpg": b"\xff\xd9", ".gif": b";", ".png": b"\0\0\0\0IEND\xaeB\x60\x82"}[suffix])


def _index(wanted, selection, scan):
    """Index requested digests only. A file name, size or timestamp is never proof."""
    if not wanted:
        return {}
    found = {}
    try:
        account = Path(db.get_account_files_dir())
        for kind, path in _cache_files(account, wanted):
            try:
                if path.stat().st_size > selection.max_bytes:
                    scan["over_limit"] += 1
                    continue
                flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
                with os.fdopen(os.open(path, flags), "rb") as handle:
                    suffix = media_suffix(handle.read(512))
                if not suffix or not MIME[suffix].startswith(kind + "/"):
                    scan["encrypted_or_unsupported"] += 1
                    continue
                data = read_local_bytes(account, path, selection.max_bytes)
                digest = hashlib.md5(data, usedforsecurity=False).hexdigest()
                if digest in wanted[kind]:
                    found[kind, digest] = (path, _complete(data, suffix))
            except PermissionError:
                raise
            except (OSError, ValueError):
                scan["unreadable"] += 1
    except PermissionError:
        raise
    except OSError:
        scan["unavailable"] += 1
    return found


def _binding(refs):
    return hashlib.sha256("".join(sorted(refs)).encode()).hexdigest() if refs else ""


def _previous(slot, saved, store, stage, selection):
    filename = saved.get("file", "")
    digest = saved.get("sha256", "")
    if (not store or not re.fullmatch("[0-9a-f]{64}", digest)
            or filename != digest + Path(filename).suffix or Path(filename).suffix not in MIME):
        return None
    try:
        source = store / filename
        account_scope.require_scope(store)
        account_scope.require_scope(source)
        outcome = stage_media(source, stage, slot["id"], slot["kind"], selection)
        if outcome["status"] == "resolved":
            file = stage.parent / outcome["path"]
            if file_hash(file) == digest:
                return outcome
            file.unlink()
    except FileNotFoundError:
        pass
    return None


def file_hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def prepare(data, stage, *, refs, mapping, mode=None, max_mb=100, saved=None, store=None):
    """Stage verified bytes once. Only local, temporary relative paths go to the renderer."""
    selection = MediaSelection(mode, max_mb=max_mb)
    slots = [slot for post in data["moments"] for slot in post["attachments"]]
    scan, paths, wanted = Counter(), {}, {}
    pending = []
    for slot in slots:
        key, kind = slot["id"], slot["kind"]
        prior = (saved or {}).get(key, {})
        digests = refs.get(key, set())
        for attr in ("file", "sha256", "status", "source", "binding"):
            slot.pop(attr, None)
        if slot.get("unlisted") or kind == "unknown":
            slot["status"] = "unlisted" if slot.get("unlisted") else "unknown"
            continue
        candidates = mapping.get(key)
        automatic = mode and selection.allows(kind)
        if not candidates and not automatic and not prior:
            slot["status"] = "not_requested"
            continue
        binding = _binding(digests)
        if candidates:
            if len(candidates) != 1:
                slot["status"] = "ambiguous"
                continue
            outcome = stage_media(candidates[0], stage, key, kind, MediaSelection(max_mb=max_mb))
            if outcome["status"] != "resolved":
                slot["status"] = "size_limit" if outcome["reason"] == "size_limit" else outcome["status"]
                continue
            paths[key] = outcome["path"]
            slot.update(status="resolved", source="mapped", binding=binding)
            continue
        if prior.get("file") and (key not in refs or prior.get("binding") == binding):
            outcome = _previous(slot, prior, store, stage, MediaSelection(max_mb=max_mb))
            if outcome:
                paths[key] = outcome["path"]
                slot.update(status="resolved", source=prior["source"], binding=prior.get("binding", ""))
                continue
            slot["status"] = "archive_missing"
        if not automatic or not digests:
            if key not in refs and prior and not prior.get("file"):
                slot["status"] = prior["status"]
            slot.setdefault("status", "no_reference" if automatic else "not_requested")
            continue
        wanted.setdefault(kind, set()).update(digests)
        pending.append((slot, digests))

    found = _index(wanted, selection, scan)
    for slot, digests in pending:
        key, kind = slot["id"], slot["kind"]
        slot.setdefault("status", "unavailable" if scan["unavailable"] else "no_match")
        for digest in sorted(digests):
            candidate = found.get((kind, digest))
            if candidate is None:
                continue
            path, complete = candidate
            if not complete:
                slot["status"] = "incomplete"
                continue
            outcome = stage_media(path, stage, key, kind, selection, expected_md5=digest)
            if outcome["status"] == "resolved":
                paths[key] = outcome["path"]
                slot.update(status="resolved", source="cache", binding=_binding(digests))
                break
            slot["status"] = "unreadable"
    data["cache_scan"] = dict(scan)
    return paths
