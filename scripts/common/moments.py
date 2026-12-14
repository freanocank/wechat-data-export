"""Read the selected account's local Moments timeline. Never follow media URLs."""

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import time
import xml.etree.ElementTree as ET
from bisect import bisect_left, bisect_right
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

import account_scope
import config
import contacts
import db

MAX_XML_BYTES = 512 * 1024
PAGE_SIZE = 128
NOTICE = "仅含本机缓存，可能缺少动态或互动记录。"
KINDS = {"image": "图片", "video": "视频", "text": "文字", "link": "链接",
         "music": "音乐", "channels": "视频号", "other": "其他"}


def _iso(seconds):
    return datetime.fromtimestamp(seconds).astimezone().isoformat(timespec="seconds")


def _window(days, start, end, all_cached, now=None):
    if start or end:
        if days is not None or all_cached or not (start and end):
            raise ValueError("请同时指定 --start 和 --end，日期范围不能与天数或全部缓存合用。")
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        if first.isoformat() != start or last.isoformat() != end or first > last:
            raise ValueError("日期需要 YYYY-MM-DD，开始日期不能晚于结束日期。")
        since = datetime.combine(first, datetime.min.time())
        until = datetime.combine(last + timedelta(days=1), datetime.min.time())
        return int(since.timestamp()), int(until.timestamp())
    if now is None:
        now = int(time.time())
    if all_cached:
        if days is not None:
            raise ValueError("全部缓存不能与天数合用。")
        return 0, now + 1
    if days is None:
        days = 7
    if type(days) is not int or not 1 <= days <= 36600:
        raise ValueError("天数需在 1 到 36600 之间。")
    return max(0, now - days * 86400), now + 1


def _checked_path(storage, name):
    path = storage / name / (name + ".db")
    for entry in (storage.parent, storage, path.parent, path):
        account_scope.require_scope(entry)
    for suffix in ("-wal", "-shm", "-journal"):
        if os.path.lexists(str(path) + suffix):
            account_scope.require_scope(str(path) + suffix)
    if not path.is_file():
        raise FileNotFoundError
    return str(path)


def _rows(path, since, until, owner):
    # In this schema time is inside XML. Fast-reject only the standard timestamp
    # shape. Parse CDATA, other variants and malformed rows in Python as well.
    tag, close = "<createTime>", "</createTime>"
    stamp = f"substr(content, instr(content, '{tag}') + {len(tag)}, {10 + len(close)})"
    canonical = "[0-9]" * 10 + close
    conditions = [
        (f"({stamp} NOT GLOB '{canonical}' OR content IS NULL OR "
         f"CAST({stamp} AS INTEGER) BETWEEN {since} AND {until - 1})")
    ]
    if owner:
        conditions.append(f"hex(user_name) = '{owner.encode().hex().upper()}'")
    sql = (
        "SELECT tid, hex(user_name) AS author_hex, "
        f"CASE WHEN length(CAST(content AS BLOB)) > {MAX_XML_BYTES} THEN 'oversize' "
        "ELSE hex(content) END AS xml_hex "
        "FROM SnsTimeLine WHERE " + " AND ".join(conditions)
    )
    if config.DB_BACKEND == "sqlite3":
        yield from db.iter_query(path, sql + " ORDER BY tid DESC", batch_size=PAGE_SIZE)
        return
    # SQLCipher CLI buffers a result set. Page by the signed primary key, not
    # OFFSET or guessed time order. Hex preserves literal newlines and commas.
    before = ""
    while True:
        page = db.query(path, sql + before + f" ORDER BY tid DESC LIMIT {PAGE_SIZE};")
        yield from page
        if len(page) < PAGE_SIZE:
            return
        before = f" AND tid < {int(page[-1]['tid'])}"


def _id(kind, account, value):
    digest = hashlib.sha256(f"{account}\0{value}".encode()).hexdigest()
    return f"{kind}_{digest[:32]}"


def _visible(extra, group):
    return [item for item in extra.findall(group + "/user_comment")
            if item.findtext("b_deleted", "0").strip() in ("", "0", "false")]


def _interactions(likes, comments, owner, author, name):
    names = {author: name, owner: "我"}
    for item in likes + comments:
        user = item.findtext("username")
        display = item.findtext("nickname")
        if user and display and display != user:
            names.setdefault(user, display)

    def who(item):
        return names.get(item.findtext("username"), "未署名")

    replies = []
    for item in comments:
        text = item.findtext("content") or ""
        if not text.strip():
            text = "[图片]" if item.findtext("comment_imageinfo_count", "0") != "0" else "[非文字评论]"
        reply = {"name": who(item), "body": text}
        target = item.findtext("ref_username")
        if target:
            reply["reply_to"] = names.get(target, "其他人")
        stamp = item.findtext("create_time", "")
        if stamp.isdigit() and len(stamp) <= 10 and int(stamp) > 0:
            reply["sent_at"] = _iso(int(stamp))
        replies.append(reply)
    return {"likes": [who(item) for item in likes], "comments": replies}


class _BadRecord(ValueError):
    pass


def _interaction_state(extra, kind, visible):
    # A missing list does not establish that there were zero reactions.
    declared = extra.findtext(kind + "_count", "")
    if declared.isdecimal() and len(declared) < 12 and int(declared) > len(visible):
        return "partial"
    if extra.find(kind + "_user_list") is None:
        return "not_recorded"
    return "present"


def _participants(likes, comments, owner, participant, comment):
    """For combined filters the same person must have written the matching comment."""
    wanted = participant.casefold()
    needle = comment.casefold()
    selected = {}
    for item in (comments if needle else likes + comments):
        if needle and needle not in item.findtext("content", "").casefold():
            continue
        user = item.findtext("username", "")
        name = "我" if user == owner else item.findtext("nickname", "")
        if not wanted or wanted in (name.casefold(), user.casefold()):
            selected[user] = name
    return selected


def _parse(row, owner, since, until, include_interactions, *, participant="", comment="", media_refs=None):
    if row["xml_hex"] == "oversize":
        raise _BadRecord("oversize")
    xml = bytes.fromhex(row["xml_hex"] or "").decode("utf-8")
    if not xml or "\0" in xml or "<!DOCTYPE" in xml or "<!ENTITY" in xml:
        raise _BadRecord("unsafe_or_empty_xml")
    root = ET.fromstring(xml)
    item = root if root.tag == "TimelineObject" else root.find("TimelineObject")
    if item is None:
        raise _BadRecord("unknown_layout")
    stamp = item.findtext("createTime", "").strip()
    ts = int(stamp) if stamp.isdecimal() and len(stamp) <= 10 else 0
    if not 0 < ts < 10**10:
        raise _BadRecord("invalid_time")
    if not since <= ts < until:
        return None
    author = bytes.fromhex(row["author_hex"]).decode("utf-8")
    if not author or (item.findtext("username") or author) != author:
        raise _BadRecord("author_mismatch")
    extra = root.find("LocalExtraInfo")
    if extra is None:
        extra = ET.Element("LocalExtraInfo")
    if extra.findtext("b_deleted", "0") not in ("0", "", "false"):
        return None
    nickname = extra.findtext("nickname") or ""
    name = nickname if nickname and nickname != author else "未署名"
    if author == owner:
        name = "我"
    card = item.find("ContentObject")
    if card is None:
        card = ET.Element("ContentObject")
    code = card.findtext("type", "")
    media = card.findall("mediaList/media")
    # A link's cover image is not a photo posted by the author.
    if card.find("finderFeed") is not None:
        kind = "视频号"
    elif card.find("musicShareItem") is not None:
        kind = "音乐"
    elif code == "15" or any(m.findtext("type") == "6" for m in media):
        kind = "视频"
    elif code in ("1", "54"):
        kind = "图片"
    elif code == "3" or card.findtext("contentUrl"):
        kind = "链接"
    elif code in ("2", "") and not media:
        kind = "文字"
    else:
        kind = "其他"
    post_id = _id("moment", owner, int(row["tid"]))
    attachments = []
    if kind in ("图片", "视频"):
        for index, node in enumerate(media):
            media_kind = {"2": "image", "6": "video"}.get(node.findtext("type"))
            slot_id = _id("attachment", post_id, index)
            attachments.append({"id": slot_id, "kind": media_kind or "unknown"})
            if media_kind and media_refs is not None:
                media_refs[slot_id] = {
                    digest.lower()
                    for tag in ("url", "uhd") for address in node.findall(tag)
                    for key in (("md5", "videomd5") if media_kind == "video" else ("md5",))
                    if re.fullmatch("[a-fA-F0-9]{32}", digest := address.get(key, ""))
                    and digest != "0" * 32
                }
        if not attachments:
            attachments.append({"id": _id("attachment", post_id, "unknown"),
                                "kind": "image" if kind == "图片" else "video",
                                "unlisted": True})
    location = item.find("location")
    likes = _visible(extra, "like_user_list")
    comments = _visible(extra, "comment_user_list")
    participants = _participants(likes, comments, owner, participant, comment) if participant or comment else None
    post = {
        "id": post_id, "published_at": _iso(ts),
        "author": {"id": _id("author", owner, author), "name": name, "is_self": author == owner},
        "type": kind, "body": item.findtext("contentDesc") or "",
        "attachments": attachments, "like_count": len(likes), "comment_count": len(comments),
        "interaction_status": {"likes": _interaction_state(extra, "like", likes),
                               "comments": _interaction_state(extra, "comment", comments)},
    }
    if location is not None:
        place = location.get("poiName") or location.get("city")
        if place:
            post["location"] = place
    if kind in ("链接", "音乐", "视频号", "其他"):
        for key, value in (
            ("title", card.findtext("title") or card.findtext("finderFeed/nickname")),
            ("description", card.findtext("finderFeed/desc") or card.findtext("description")),
            ("source", item.findtext("appInfo/appName") or item.findtext("sourceNickName")),
        ):
            if value:
                post[key] = value
    if include_interactions:
        post.update(_interactions(likes, comments, owner, author, name))
    return ts, author, post, participants


def _author_filter(storage, author, records):
    authors = {r[1]: r[1] for r in records}
    if author in authors:
        return author, None
    try:
        _checked_path(storage, "contact")
    except FileNotFoundError:
        pass
    matches = {user: display for _, user, display in contacts.find_contact(author, authors)}
    for _, user, post, _ in records:
        name = post["author"]["name"]
        if name != "未署名" and author.casefold() in name.casefold():
            matches.setdefault(user, name)
    if len(matches) == 1:
        return next(iter(matches)), None
    if not matches:
        return None, {"error": "范围内没有匹配的朋友圈作者。", "candidates": []}
    return None, {
        "error": "匹配到多个朋友圈作者，请使用具体 wxid 选择。",
        "candidates": [{"wxid": k, "display": v} for k, v in list(matches.items())[:10]],
    }


def _select(records, participant, keyword, kind, include_interactions):
    records = [r for r in records if (not kind or r[2]["type"] == kind)
               and (r[3] is None or r[3])]
    if participant:
        matches = {user: name for r in records for user, name in r[3].items()}
        if participant in matches:
            records = [r for r in records if participant in r[3]]
        elif len(matches) > 1:
            return [], {"error": "互动人重名，请用具体 wxid 选择。",
                        "candidates": [{"wxid": k, "display": v} for k, v in list(matches.items())[:10]]}
    if keyword:
        needle = keyword.casefold()
        fields = ("body", "title", "description", "source", "location")
        records = [r for r in records if any(needle in r[2].get(k, "").casefold() for k in fields)
                   or (include_interactions and any(needle in c["body"].casefold() for c in r[2]["comments"]))]
    return records, None


def _scope(account, *fields):
    return _id("scope", account, json.dumps(fields, ensure_ascii=False, separators=(",", ":")))


def _cursor_window(cursor, days, start, end, all_cached):
    if not cursor:
        return _window(days, start, end, all_cached), None
    # Keep the first request's rolling window fixed. The boundary is a sort
    # key, so the prior row can disappear without restarting or repeating.
    match = re.fullmatch(r"v1\.([0-9]{1,11})\.([0-9]{1,10})\.([a-f0-9-]+)\.(scope_[a-f0-9]{32})", cursor)
    if not match:
        raise ValueError
    until, stamp, seen, signature = match.groups()
    if any(len(key) != 32 for key in seen.split("-")):
        raise ValueError
    window = _window(days, start, end, all_cached, now=int(until) - 1)
    if window[1] != int(until) or not window[0] <= int(stamp) < window[1]:
        raise ValueError
    if not start and int(until) > int(time.time()) + 1:
        raise ValueError
    return window, (-int(stamp), set(seen.split("-")), signature)


def read_moments(*, days=None, start="", end="", mine=False, author="", keyword="",
                 include_interactions=False, limit=20, offset=0, all_cached=False,
                 comment="", participant="", kind="", cursor="", context=None):
    """Return one page, or the selected range for CLI export when limit=None.

    Optional CLI context carries private media references and account binding
    in memory. Neither is part of the MCP response.
    """
    if ((limit is not None and (type(limit) is not int or not 1 <= limit <= 2000))
            or type(offset) is not int or offset < 0 or (offset and cursor)):
        return {"error": "条数需在 1 到 2000 之间，偏移量不得为负。游标和偏移量不能合用。"}
    if (mine and author) or any(v and not v.strip() for v in (author, keyword, comment, participant, kind)):
        return {"error": "仅本人和指定作者不能同时使用，筛选条件不能只含空白。"}
    kind = KINDS.get(kind.lower(), kind)
    if kind and kind not in KINDS.values():
        return {"error": "未知类型，请选择图片、视频、文字、链接、音乐、视频号或其他。"}
    try:
        (since, until), boundary = _cursor_window(cursor, days, start, end, all_cached)
        window = {"start": _iso(since) if since else None, "end_exclusive": _iso(until)}
    except (ValueError, TypeError, OSError, OverflowError):
        return {"error": "翻页游标或日期范围无效。" if cursor else "请指定有效天数、全部缓存或一对有序的 YYYY-MM-DD 日期。"}
    try:
        storage = Path(db.find_data_dir())
        path = _checked_path(storage, "sns")
        columns = {column["name"] for column in db.query(path, "PRAGMA table_info(SnsTimeLine);")}
        if not {"tid", "user_name", "content"} <= columns:
            return {"error": "当前缓存的朋友圈表结构暂不支持。"}
        owner = db.get_my_wxid()
        if not owner:
            raise PermissionError
        records, failures = [], Counter()
        refs = {} if context is not None else None
        if context is not None:
            context["unparsed"] = []
        for row in _rows(path, since, until, owner if mine else ""):
            try:
                record = _parse(row, owner, since, until, include_interactions, participant=participant,
                                comment=comment, media_refs=refs)
            except (ValueError, TypeError, ET.ParseError, OverflowError, OSError) as exc:
                reason = str(exc) if isinstance(exc, _BadRecord) else "invalid_record"
                failures[reason] += 1
                if context is not None:
                    context["unparsed"].append({"id": _id("moment", owner, row["tid"]), "reason": reason})
                continue
            if record:
                records.append(record)
        selected = ""
        if author:
            selected, error = _author_filter(storage, author.strip(), records)
            if error:
                return error
            records = [r for r in records if r[1] == selected]
    except PermissionError:
        return {"error": "请确认账号选择及本地访问权限，未读取其他账号。"}
    except FileNotFoundError:
        return {"error": "未找到所选账号的本地朋友圈缓存，请检查电脑端朋友圈或本地快照。"}
    except (OSError, RuntimeError, ValueError, sqlite3.DatabaseError, subprocess.SubprocessError):
        return {"error": "无法读取本地朋友圈缓存，请检查账号、快照和数据库可读性。"}
    records, error = _select(records, participant, keyword, kind, include_interactions)
    if error:
        return error
    identity = _scope(storage.parent.name, owner, selected, mine, keyword.casefold(), comment.casefold(),
                      participant, kind, include_interactions)
    filters = _scope(identity, days if days is not None else 7, start, end, all_cached, since, until)
    # SQL already orders ties by the signed primary key. Remember only the
    # IDs read at the boundary second, never raw database identifiers.
    records.sort(key=lambda r: -r[0])
    if boundary:
        if filters != boundary[2]:
            return {"error": "账号或筛选条件已变化，请重新读取第一页。"}
        left = bisect_left(records, boundary[0], key=lambda r: -r[0])
        right = bisect_right(records, boundary[0], key=lambda r: -r[0])
        ties = records[left:right]
        seen = [r for r in ties if r[2]["id"][7:] in boundary[1]]
        records[left:right] = seen + [r for r in ties if r[2]["id"][7:] not in boundary[1]]
        offset = left + len(seen)
    stop = offset + limit if limit is not None else None
    page = records[offset:stop]
    posts = [r[2] for r in page]
    following = offset + len(posts)
    next_cursor = None
    if page and following < len(records):
        stamp = page[-1][0]
        left = bisect_left(records, -stamp, key=lambda r: -r[0])
        seen_ids = {r[2]["id"][7:] for r in records[left:following]}
        if boundary and boundary[0] == -stamp:
            seen_ids.update(boundary[1])
        next_cursor = f"v1.{until}.{stamp}.{'-'.join(sorted(seen_ids))}.{filters}"
    if context is not None:
        context.update(scope=identity, refs={s["id"]: refs.get(s["id"], set())
                                            for p in posts for s in p["attachments"]})
    result = {
        "schema_version": 1, "source": "wechat_moments_cache", "notice": NOTICE,
        "range": window, "include_interactions": include_interactions, "skipped": sum(failures.values()),
        "scan_failures": dict(failures), "count": len(posts), "total": len(records), "offset": offset,
        "next_offset": following if following < len(records) else None, "next_cursor": next_cursor,
        "moments": posts,
    }
    result["coverage"] = coverage(result)
    return result


def coverage(data):
    posts = data["moments"]
    slots = [slot for p in posts for slot in p["attachments"]]
    return {
        "posts": len(posts), "by_type": dict(Counter(p["type"] for p in posts)),
        "scan_failures": data["scan_failures"], "media_slots": len(slots),
        "media": dict(Counter(s.get("status", "not_requested") for s in slots)),
        "interaction_lists": {
            k: dict(Counter(p["interaction_status"][k] for p in posts)) for k in ("likes", "comments")
        },
        "unrecognized_posts": sum(p["type"] == "其他" for p in posts),
        "retained_posts": sum(bool(p.get("retained")) for p in posts),
        "complete_history_verified": False,
    }
