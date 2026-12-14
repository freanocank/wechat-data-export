"""Exercise the same synthetic timeline through the CLI, SQLite and MCP."""

import asyncio
import json
import os
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
from datetime import datetime
from html import escape
from pathlib import Path

import moments
import moments_archive
import pytest
import query
from conftest import SAMPLE_WXID, own_test_files

import config
import db

OWNER = "wxid_test001"
WHEN = int(datetime(2026, 3, 8, 12).timestamp())
DATES = {"start": "2026-03-08", "end": "2026-03-08"}
PRIVATE = "never-return"
INTERACTIONS = """
<like_user_list>
 <user_comment><username>user2</username><nickname>小白</nickname></user_comment>
 <user_comment><nickname>never-return</nickname><b_deleted>1</b_deleted></user_comment>
</like_user_list>
<comment_user_list>
 <user_comment><username>user3</username><nickname>小青</nickname><content>评论 &amp; &lt;字&gt;</content>
 <ref_username>user2</ref_username><create_time>1700000000</create_time></user_comment>
 <user_comment><b_deleted>1</b_deleted><content>never-return</content></user_comment>
</comment_user_list>
"""
IMAGE = """<type>1</type><mediaList><media><type>2</type>
<url key="never-return">https://example.invalid/never-return</url>
<thumb token="never-return"/></media></mediaList>"""


def xml(body, user=SAMPLE_WXID, name="小明", ts=WHEN, card="<type>2</type>", extra=""):
    return (f"<SnsDataItem><TimelineObject><username>{escape(user)}</username>"
            f"<createTime>{ts}</createTime><contentDesc>{escape(body)}</contentDesc>"
            '<location poiName="江边" longitude="never-return"/>'
            f"<ContentObject>{card}</ContentObject></TimelineObject>"
            f"<LocalExtraInfo><nickname>{escape(name)}</nickname>{extra}</LocalExtraInfo></SnsDataItem>")


def insert(path, *rows):
    with closing(sqlite3.connect(path)) as con, con:
        con.executemany("INSERT INTO SnsTimeLine (tid,user_name,content) VALUES (?,?,?)", rows)


@pytest.fixture
def timeline(win_backend, monkeypatch, tmp_path):
    monkeypatch.delenv("WECHAT_ACCOUNT", raising=False)
    monkeypatch.setattr(config, "CONTACTS_FILE", str(tmp_path / "contacts.json"))
    monkeypatch.setattr(moments.time, "time", lambda: WHEN + 1)
    path = Path(db.find_data_dir()) / "sns" / "sns.db"
    path.parent.mkdir()
    with closing(sqlite3.connect(path)) as con, con:
        con.execute("CREATE TABLE SnsTimeLine(tid INTEGER PRIMARY KEY, user_name TEXT, content TEXT, pack_info_buf TEXT)")
        con.execute("CREATE TABLE SnsDraft(content TEXT)")
        con.execute("INSERT INTO SnsDraft VALUES ('never-return')")
    own_test_files(path.parent, path, path.parents[1] / "contact")
    return path


def test_time_order_inclusive_dates_signed_ids_and_page_after_keyword(timeline):
    start = int(datetime(2026, 3, 8).timestamp())
    last = int(datetime(2026, 3, 9).timestamp()) - 1
    insert(timeline,
           (-2, SAMPLE_WXID, xml("lower Case", ts=start)),
           (-9, SAMPLE_WXID, xml("case", ts=last)),
           (-8, SAMPLE_WXID, xml("first", ts=last)),
           (1, SAMPLE_WXID, xml("case", ts=start - 1)),
           (2, SAMPLE_WXID, xml("case", ts=last + 1)))
    result = moments.read_moments(**DATES)
    assert [p["body"] for p in result["moments"]] == ["first", "case", "lower Case"]
    assert result["range"]["end_exclusive"].startswith("2026-03-09T00:00:00")
    first = moments.read_moments(**DATES, keyword="CASE", limit=1)
    assert first["total"] == 2 and first["next_offset"] == 1
    second = moments.read_moments(**DATES, keyword="case", limit=1, offset=first["next_offset"])
    assert second["next_offset"] is None and second["moments"][0]["body"] == "lower Case"
    assert moments.read_moments(**DATES, offset=3)["count"] == 0
    assert moments.read_moments(keyword="' OR 1=1 --")["count"] == 0


def test_owner_author_by_remark_and_timeline_only_nickname(timeline):
    insert(timeline,
           (1, SAMPLE_WXID, xml("peer")),
           (2, "other", xml("another", user="other", name="小明同学")),
           (3, OWNER, xml("mine", user=OWNER)))
    mine, = moments.read_moments(mine=True)["moments"]
    assert mine["author"]["is_self"] and mine["author"]["name"] == "我"
    assert mine["body"] == "mine"
    assert moments.read_moments(author="备注名")["moments"][0]["body"] == "peer"
    assert moments.read_moments(author="同学")["moments"][0]["body"] == "another"
    choices = moments.read_moments(author="小明")
    assert {c["wxid"] for c in choices["candidates"]} == {SAMPLE_WXID, "other"}
    assert "moments" not in choices
    assert moments.read_moments(author=SAMPLE_WXID)["count"] == 1
    assert moments.read_moments(author="absent")["candidates"] == []


def test_opt_in_interactions_no_credentials_raw_ids_or_deleted_content(timeline):
    original = ' A\n<&>  "text" 😀  '
    insert(timeline, (1, SAMPLE_WXID, xml(original, card=IMAGE, extra=INTERACTIONS)))
    default = moments.read_moments()
    post, = default["moments"]
    assert post["body"] == original
    assert post["like_count"] == post["comment_count"] == 1
    assert post["location"] == "江边" and post["type"] == "图片"
    assert "comments" not in post and "likes" not in post
    assert "小青" not in json.dumps(default, ensure_ascii=False)
    detailed = moments.read_moments(include_interactions=True)
    detail, = detailed["moments"]
    assert detail["likes"] == ["小白"]
    comment, = detail["comments"]
    assert comment["name"] == "小青" and comment["reply_to"] == "小白"
    assert comment["body"] == "评论 & <字>" and comment["sent_at"]
    assert post["attachments"] == detail["attachments"]
    for token in (SAMPLE_WXID, OWNER, PRIVATE, "https:", "SnsDataItem", "user2", str(timeline)):
        assert token not in json.dumps(detailed, ensure_ascii=False)


def test_cards_not_treated_as_direct_images_and_broken_rows_reported(timeline):
    link = ('<type>3</type><title>Paper</title><description>摘要</description>'
            '<mediaList><media><type>2</type></media></mediaList>')
    finder = '<type>28</type><finderFeed><nickname>频道</nickname><desc>原文</desc></finderFeed>'
    insert(timeline,
           (1, SAMPLE_WXID, xml("", card=link)),
           (2, SAMPLE_WXID, xml("", card=finder)),
           (3, SAMPLE_WXID, xml("", card="<type>15</type><mediaList><media><type>6</type></media></mediaList>")),
           (4, SAMPLE_WXID, xml("cached", ts=f"<![CDATA[{WHEN}]]>")),
           (5, SAMPLE_WXID, "<broken"),
           (6, SAMPLE_WXID, '<!DOCTYPE a [<!ENTITY b "forbidden">]>' + xml("unsafe")),
           (7, SAMPLE_WXID, xml("wrong author", user="elsewhere")),
           (8, SAMPLE_WXID, xml("deleted", extra="<b_deleted>1</b_deleted>")),
           (9, SAMPLE_WXID, xml("X" * moments.MAX_XML_BYTES)))
    result = moments.read_moments()
    assert result["skipped"] == 4
    assert [p["type"] for p in result["moments"]] == ["文字", "视频", "视频号", "链接"]
    assert result["moments"][1]["attachments"][0]["kind"] == "video"
    assert moments.read_moments(keyword="原文")["moments"][0]["title"] == "频道"
    post, = moments.read_moments(keyword="paper")["moments"]
    assert post["description"] == "摘要" and not post["attachments"]


@pytest.mark.parametrize("kwargs", [
    {"limit": 0}, {"limit": True}, {"limit": 2001}, {"offset": -1}, {"days": False},
    {"days": 0}, {"start": DATES["start"]}, {"end": DATES["end"]}, {"days": 3, **DATES},
    {"all_cached": True, **DATES}, {"start": "2026-03-09", "end": DATES["end"]},
    {"mine": True, "author": "x"}, {"author": " "}, {"keyword": "\n"},
])
def test_invalid_request_rejected_before_access(monkeypatch, kwargs):
    monkeypatch.setattr(db, "find_data_dir", lambda: pytest.fail("unexpected database access"))
    assert "error" in moments.read_moments(**kwargs)


def test_missing_unknown_or_unreadable_cache_is_not_an_empty_feed(timeline):
    assert moments.read_moments()["total"] == 0
    with closing(sqlite3.connect(timeline)) as con, con:
        con.execute("DROP TABLE SnsTimeLine")
    assert "结构" in moments.read_moments()["error"]
    timeline.write_bytes(b"not a database")
    assert "无法读取" in moments.read_moments()["error"]
    timeline.unlink()
    assert "未找到" in moments.read_moments()["error"]
    assert not timeline.exists()


@pytest.mark.skipif(os.name == "nt", reason="symlink creation can require privileges")
def test_rejects_redirected_sns_and_output(timeline, tmp_path):
    target = tmp_path / "elsewhere.db"
    timeline.rename(target)
    timeline.symlink_to(target)
    assert "权限" in moments.read_moments()["error"]
    output = tmp_path / "fresh.txt"
    output.symlink_to(target)
    before = target.read_bytes()
    with pytest.raises(FileExistsError):
        moments_archive.write_export({}, output)
    assert target.read_bytes() == before


def test_switch_selected_account_no_cross_account_fallback(timeline, monkeypatch):
    import shutil
    account = timeline.parents[2]
    other = account.with_name("wxid_other_a1f1")
    shutil.copytree(account, other)
    own_test_files(other, *other.rglob("*"))
    insert(timeline, (1, SAMPLE_WXID, xml("one")))
    insert(other / timeline.relative_to(account), (1, SAMPLE_WXID, xml("two")))
    ids = []
    for folder, expected in [(account, "one"), (other, "two"), (account, "one")]:
        monkeypatch.setenv("WECHAT_ACCOUNT", folder.name)
        post, = moments.read_moments()["moments"]
        assert post["body"] == expected
        ids.append(post["id"])
    assert ids[0] == ids[2] and ids[0] != ids[1]
    monkeypatch.delenv("WECHAT_ACCOUNT")
    assert "权限" in moments.read_moments()["error"]


def test_sqlcipher_page_boundary_with_negative_key_and_literal_newlines(timeline, monkeypatch):
    insert(timeline, *((-i, SAMPLE_WXID, xml(f"{i},\n中", ts=WHEN - i)) for i in range(1, 7)))
    monkeypatch.setattr(moments, "PAGE_SIZE", 2)
    monkeypatch.setattr(config, "DB_BACKEND", "sqlcipher")
    monkeypatch.setattr(db, "find_data_dir", lambda: str(timeline.parents[1]))
    monkeypatch.setattr(db, "query", lambda p, sql: [
        {k: str(v) for k, v in dict(row).items()} for row in db._exec_sqlite3(p, sql)])
    result = moments.read_moments()
    assert [post["body"] for post in result["moments"]] == [f"{i},\n中" for i in range(1, 7)]


def test_isolated_cli_loads_export_modules_before_validating_options(tmp_path):
    # Embedded Python omits the script directory. Reject this request before accessing any account.
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", str(Path(query.__file__).resolve()),
         "moments", "--delta", "changes.json"],
        cwd=tmp_path, capture_output=True, timeout=30,
    )
    assert result.returncode == 2 and b"--archive" in result.stderr, result.stderr
    assert not list(tmp_path.iterdir())


def test_cli_export_defaults_and_safe_html(timeline, tmp_path, monkeypatch, capsys):
    hostile = '</script><img src=x onerror="alert(1)">'
    insert(timeline, *((i, SAMPLE_WXID, xml(hostile, name="<b>name</b>", card=IMAGE)) for i in range(21)))

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["query.py", "moments", "--json", *map(str, args)])
        query.main()
        return json.loads(capsys.readouterr().out)

    assert run()["count"] == 20
    archive = tmp_path / "review.json"
    receipt = run("-o", archive)
    assert receipt["count"] == 21 and "moments" not in receipt
    data = json.loads(archive.read_text(encoding="utf-8"))
    key = data["moments"][0]["attachments"][0]["id"]
    (tmp_path / "picture.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"sample")
    mapping = tmp_path / "map.json"
    mapping.write_text(json.dumps({key: "picture.png", "unselected": "unknown.jpg"}))
    reader = tmp_path / "review.html"
    run("-o", reader, "--media-map", mapping)
    rendered = reader.read_text(encoding="utf-8")
    assert hostile not in rendered and escape(hostile) in rendered and "<b>name</b>" not in rendered
    assert "default-src 'none'" in rendered and "script-src 'sha256-" in rendered
    assert rendered.count("data:image/png;base64,") == 1 and rendered.count("未嵌入") == 20
    assert PRIVATE not in rendered and str(tmp_path) not in rendered
    txt = tmp_path / "review.txt"
    run("-o", txt, "-n", "1")
    assert txt.read_text(encoding="utf-8").count(hostile) == 1
    if os.name != "nt":
        for path in (archive, reader, txt):
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
    with pytest.raises(SystemExit):
        run("-o", reader)
    assert reader.read_text(encoding="utf-8") == rendered


def test_explicit_all_and_scoped_video_export(timeline, tmp_path):
    card = "<type>15</type><mediaList><media><type>6</type></media></mediaList>"
    insert(timeline, (1, SAMPLE_WXID, xml("old", ts=WHEN - 9 * 86400, card=card)))
    assert not moments.read_moments()["moments"]
    data = moments.read_moments(all_cached=True)
    slot, = data["moments"][0]["attachments"]
    clip = tmp_path / "movie.mp4"
    clip.write_bytes(b"\x00\x00\x00\x20ftypisom" + bytes(120))
    path = tmp_path / "reader.html"
    moments_archive.write_export(data, path, {slot["id"]: [clip]})
    page = path.read_text(encoding="utf-8")
    assert "data:video/mp4;base64," in page and "朋友圈视频" in page
    assert "autoplay" not in page and "movie.mp4" not in page


def test_ambiguous_author_no_file_and_missing_owner_never_expands_scope(timeline, tmp_path, monkeypatch, capsys):
    insert(timeline, (1, SAMPLE_WXID, xml("a")), (2, "second", xml("b", user="second")))
    path = tmp_path / "reader.html"
    monkeypatch.setattr(sys, "argv", ["query.py", "moments", "--author", "小明", "--json", "-o", str(path)])
    with pytest.raises(SystemExit) as result:
        query.main()
    assert result.value.code == 1 and not path.exists()
    assert len(json.loads(capsys.readouterr().out)["candidates"]) == 2
    monkeypatch.setattr(db, "get_my_wxid", lambda: "")
    assert "error" in moments.read_moments(mine=True)


def test_mcp_query_and_limit(timeline):
    from mcp.shared.memory import create_connected_server_and_client_session

    import server

    insert(timeline, (-2, SAMPLE_WXID, xml("test", extra=INTERACTIONS)))
    assert "error" in json.loads(server.wechat_read_moments(limit=101))

    async def verify():
        async with create_connected_server_and_client_session(server.mcp) as client:
            result = await client.call_tool("wechat_read_moments", {
                "keyword": "TEST", "kind": "text", "participant": "小青", "comment": "评论", **DATES})
            assert not result.isError
            post, = json.loads(result.content[0].text)["moments"]
            assert post["body"] == "test" and "comments" not in post
    asyncio.run(verify())


def test_cursor_holds_window_across_new_posts_and_deleted_boundary(timeline, monkeypatch):
    insert(timeline, *((i, SAMPLE_WXID, xml(f"tied-{i}")) for i in range(6)),
           (10, SAMPLE_WXID, xml("first", ts=WHEN + 1)),
           (11, SAMPLE_WXID, xml("last", ts=WHEN + 1 - 86400)))
    first = moments.read_moments(days=1, limit=3)
    assert [r["body"] for r in first["moments"]] == ["first", "tied-5", "tied-4"]
    with closing(sqlite3.connect(timeline)) as con, con:
        con.execute("DELETE FROM SnsTimeLine WHERE tid=4")
    monkeypatch.setattr(moments.time, "time", lambda: WHEN + 600)
    insert(timeline, (12, SAMPLE_WXID, xml("new", ts=WHEN + 3)),
           (13, SAMPLE_WXID, xml("late", ts=WHEN + 1)))
    seen = []
    cursor = first["next_cursor"]
    assert "error" in moments.read_moments(days=1, keyword="tied", cursor=cursor)
    assert "error" in moments.read_moments(days=1, cursor=cursor, offset=1)
    assert "error" in moments.read_moments(cursor="invalid")
    while cursor:
        result = moments.read_moments(days=1, cursor=cursor, limit=2)
        assert result["range"] == first["range"]
        seen.extend(r["body"] for r in result["moments"])
        cursor = result["next_cursor"]
    assert seen == ["tied-3", "tied-2", "tied-1", "tied-0", "last"]


def test_comment_and_participant_privacy_and_kind(timeline):
    insert(timeline, (1, SAMPLE_WXID, xml("pic", card=IMAGE, extra=INTERACTIONS)),
           (2, SAMPLE_WXID, xml("text")))
    assert moments.read_moments(keyword="评论")["count"] == 0
    assert moments.read_moments(keyword="评论", include_interactions=True)["count"] == 1
    assert moments.read_moments(comment="评论", participant="小白")["count"] == 0
    assert moments.read_moments(participant="小白")["count"] == 1
    filtered = moments.read_moments(comment="评论", participant="user3", kind="image")
    assert filtered["count"] == 1 and "小青" not in json.dumps(filtered, ensure_ascii=False)
    assert "comments" not in filtered["moments"][0]
    assert moments.read_moments(comment=PRIVATE)["count"] == 0
    assert moments.read_moments(participant="小青", kind="文字")["count"] == 0
    assert "error" in moments.read_moments(kind="invalid")
    insert(timeline, (3, SAMPLE_WXID, xml("another", extra=INTERACTIONS.replace("user3", "user6"))))
    ambiguous = moments.read_moments(participant="小青")
    assert len(ambiguous["candidates"]) == 2 and "moments" not in ambiguous


def _sync(archive, *, path=None, delta=None, report=None, mode=None, mapping=None, **kwargs):
    if os.name == "nt" and archive:
        # CI may run elevated. Scope adjustments apply only to this test's temp files.
        if archive.exists():
            own_test_files(archive.absolute())
        if mode:
            assets = archive.absolute().with_name(archive.name + ".assets-moments")
            assets.mkdir(exist_ok=True)
            own_test_files(assets, *assets.iterdir())
    context = {}
    data = moments.read_moments(limit=None, context=context, **kwargs)
    assert not data.get("error")
    moments_archive.write_export(data, path, mapping, context=context, archive=archive,
                                 delta=delta, report=report, mode=mode)
    return data


def test_incremental_update_keeps_missing_posts_and_tracks_changed_interactions(timeline, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = Path("archive.json")
    insert(timeline, (1, SAMPLE_WXID, xml("stay", extra=INTERACTIONS)),
           (2, SAMPLE_WXID, xml("gone")), (3, SAMPLE_WXID, xml("unchanged")))
    first = _sync(path, include_interactions=True)
    assert first["sync"]["added"] == 3
    with closing(sqlite3.connect(timeline)) as con, con:
        con.execute("DELETE FROM SnsTimeLine WHERE tid=2")
        updated = xml("stay", extra=INTERACTIONS.replace("评论", "new reply").replace("小白", "Alice"))
        con.execute("UPDATE SnsTimeLine SET content=? WHERE tid=1", (updated,))
    insert(timeline, (4, SAMPLE_WXID, xml("new")))
    delta = Path("delta.json")
    second = _sync(path, include_interactions=True, delta=delta, path=Path("combined.html"))
    assert second["sync"] == {"added": 1, "updated": 1, "unchanged": 1, "retained": 1}
    exported = json.loads(delta.read_text(encoding="utf-8"))
    assert {p["body"] for p in exported["moments"]} == {"new", "stay"}
    posts = {p["body"]: p for p in second["moments"]}
    assert posts["gone"]["retained"] and posts["stay"]["likes"] == ["Alice"]
    assert posts["stay"]["comments"][0]["body"] == "new reply & <字>"
    assert "本次未读到" in Path("combined.html").read_text(encoding="utf-8")
    third = _sync(path, include_interactions=True, delta=Path("unchanged.json"))
    assert third["count"] == 4 and third["sync"]["unchanged"] == 3
    assert json.loads(Path("unchanged.json").read_text(encoding="utf-8"))["count"] == 0
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    before = path.read_bytes()
    with pytest.raises(ValueError, match="different_archive_scope"):
        _sync(path, include_interactions=False)
    with pytest.raises(ValueError, match="different_archive_scope"):
        _sync(path, include_interactions=True, mine=True)
    assert path.read_bytes() == before and not Path("archive.json.lock").exists()


def test_missing_list_and_explicit_empty_have_different_meaning(timeline, tmp_path):
    archive = tmp_path / "saved.json"
    insert(timeline, (1, SAMPLE_WXID, xml("body", extra=INTERACTIONS)))
    _sync(archive, include_interactions=True)
    for extra, expected, count in [("", "retained", 1), ("<comment_count>3</comment_count>", "retained", 1),
                                   ("<comment_user_list/>", "present", 0)]:
        with closing(sqlite3.connect(timeline)) as con, con:
            con.execute("UPDATE SnsTimeLine SET content=?", (xml("body", extra=extra),))
        result = _sync(archive, include_interactions=True)
        post, = result["moments"]
        assert post["interaction_status"]["comments"] == expected
        assert post["comment_count"] == len(post["comments"]) == count


def test_report_discloses_skipped_rows_without_private_data(timeline, tmp_path):
    insert(timeline, (1, SAMPLE_WXID, xml("private post", card=IMAGE, extra="<comment_count>7</comment_count>")),
           (2, SAMPLE_WXID, "<broken"), (3, SAMPLE_WXID, xml("x" * moments.MAX_XML_BYTES)))
    report = tmp_path / "summary.json"
    _sync(None, report=report)
    output = report.read_text(encoding="utf-8")
    data = json.loads(output)
    assert data["summary"]["scan_failures"] == {"invalid_record": 1, "oversize": 1}
    assert len(data["unparsed"]) == 2
    assert data["posts"][0]["interaction_status"] == {"likes": "not_recorded", "comments": "partial"}
    assert data["summary"]["media"] == {"not_requested": 1}
    assert not any(token in output for token in ("private post", "小明", SAMPLE_WXID, str(tmp_path), PRIVATE))


def test_rejects_corrupted_archive_and_cleans_failed_writes(timeline, tmp_path, monkeypatch):
    import moments_history
    archive = tmp_path / "saved.json"
    archive.write_text('{"unrelated": true}', encoding="utf-8")
    with pytest.raises(ValueError, match="invalid_archive"):
        _sync(archive)
    assert archive.read_text(encoding="utf-8") == '{"unrelated": true}'
    archive.unlink()
    _sync(archive)
    before = archive.read_bytes()
    monkeypatch.setattr(moments_history.os, "replace", lambda *_: (_ for _ in ()).throw(OSError("write failed")))
    with pytest.raises(OSError, match="write failed"):
        _sync(archive)
    assert archive.read_bytes() == before
    assert not list(tmp_path.glob(".moments-*.json")) and not list(tmp_path.glob("*.lock"))


def _cache(tmp_path, monkeypatch):
    account = tmp_path / "account"
    sns = account / "cache" / "2026-03" / "Sns"
    for name in ("Img", "Video"):
        (sns / name / "ac").mkdir(parents=True)
    own_test_files(account, *account.rglob("*"))
    monkeypatch.setattr(db, "get_account_files_dir", lambda: str(account))
    return sns


def _card(data, video=False):
    import hashlib
    digest = hashlib.md5(data, usedforsecurity=False).hexdigest()
    return (f'<type>{15 if video else 1}</type><mediaList><media><type>{6 if video else 2}</type>'
            f'<url md5="{digest}" token="never-return">https://example.invalid/never-return</url>'
            '</media></mediaList>')


def test_local_media_matches_bytes_only_reuses_archive_and_skips_incomplete(timeline, tmp_path, monkeypatch):
    import base64
    folder = _cache(tmp_path, monkeypatch)
    image = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAFgQIA"
                             "Y47zCgAAAABJRU5ErkJggg==")
    clip = b"\0\0\0\x0cftypisom\0\0\0\x09moovx\0\0\0\x09mdaty"
    for name, raw in (("Img/ac/random", image), ("Video/ac/random.mp4", clip), ("Img/ac/bad", image[:-6]),
                      ("Img/ac/encrypted", b"\x07\x08V" + image)):
        (folder / name).write_bytes(raw)
        own_test_files(folder / name)
    insert(timeline, (1, SAMPLE_WXID, xml("photo", card=_card(image))),
           (2, SAMPLE_WXID, xml("clip", card=_card(clip, video=True))),
           (3, SAMPLE_WXID, xml("not cached", card=_card(b"absent"))),
           (4, SAMPLE_WXID, xml("broken", card=_card(image[:-6]))),
           (5, SAMPLE_WXID, xml("unknown", card=IMAGE)))
    archive = tmp_path / "archive.json"
    result = _sync(archive, path=tmp_path / "reader.html", mode="all")
    assert result["coverage"]["media"] == {"resolved": 2, "no_match": 1, "incomplete": 1, "no_reference": 1}
    assert result["cache_scan"]["encrypted_or_unsupported"] == 1
    saved = json.loads(archive.read_text(encoding="utf-8"))
    assert len(list((tmp_path / saved["assets_directory"]).iterdir())) == 2
    for name in ("Img/ac/random", "Video/ac/random.mp4"):
        (folder / name).unlink()
    result = _sync(archive, path=tmp_path / "next.html", mode="all")
    assert result["sync"]["unchanged"] == 5
    page = (tmp_path / "next.html").read_text(encoding="utf-8")
    assert page.count("data:image/png;base64,") == page.count("data:video/mp4;base64,") == 1
    assert str(folder) not in page and PRIVATE not in page
    assert "文件不完整" in page
    # A changed attachment at the same ordinal must not inherit the prior photo.
    with closing(sqlite3.connect(timeline)) as con, con:
        con.execute("UPDATE SnsTimeLine SET content=? WHERE tid=1", (xml("photo", card=_card(b"new")),))
    changed = _sync(archive, mode="all")
    assert changed["coverage"]["media"]["resolved"] == 1


@pytest.mark.skipif(os.name == "nt", reason="symlinks can require privileges")
def test_automatic_media_does_not_follow_redirected_cache(timeline, tmp_path, monkeypatch):
    root = _cache(tmp_path, monkeypatch)
    (root / "Img/ac/link").symlink_to(timeline)
    insert(timeline, (1, SAMPLE_WXID, xml("pic", card=_card(b"untrusted"))))
    archive = tmp_path / "archive.json"
    with pytest.raises(PermissionError):
        _sync(archive, mode="images")
    assert not archive.exists() and not list(tmp_path.glob("*.lock"))


def test_archive_lock_and_cross_account_reuse_are_rejected(timeline, tmp_path, monkeypatch):
    import shutil
    first = timeline.parents[2]
    second = first.with_name("wxid_alternate_0055")
    shutil.copytree(first, second)
    own_test_files(second, *second.rglob("*"))
    insert(timeline, (1, SAMPLE_WXID, xml("first only")))
    insert(second / timeline.relative_to(first), (1, SAMPLE_WXID, xml("second only")))
    monkeypatch.setenv("WECHAT_ACCOUNT", first.name)
    archive = tmp_path / "history.json"
    _sync(archive)
    before = archive.read_bytes()
    lock = tmp_path / "history.json.lock"
    lock.touch()
    with pytest.raises(FileExistsError):
        _sync(archive)
    assert lock.exists()
    lock.unlink()
    monkeypatch.setenv("WECHAT_ACCOUNT", second.name)
    with pytest.raises(ValueError, match="different_archive_scope"):
        _sync(archive)
    assert archive.read_bytes() == before and b"second only" not in before


def test_cli_report_only_and_paginated_archive_rejection(timeline, tmp_path, monkeypatch, capsys):
    insert(timeline, (1, SAMPLE_WXID, xml("private record", card=IMAGE)))
    report = tmp_path / "report.json"
    monkeypatch.setattr(sys, "argv", ["query.py", "moments", "--media", "all", "--report", str(report), "--json"])
    query.main()
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["report"] == str(report)
    assert "moments" not in receipt
    assert json.loads(report.read_text(encoding="utf-8"))["summary"]["media"] == {"no_reference": 1}
    assert "private record" not in report.read_text(encoding="utf-8")
    archive = tmp_path / "history.json"
    monkeypatch.setattr(sys, "argv", ["query.py", "moments", "--archive", str(archive), "--limit", "1"])
    with pytest.raises(SystemExit):
        query.main()
    assert not archive.exists()
