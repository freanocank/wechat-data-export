"""Single-file offline Moments reader and private JSON / text exports."""

import base64
import hashlib
import json
import os
from collections import Counter
from datetime import date, datetime, timedelta
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory

import moments
import moments_history
import moments_media
from media_selection import media_markup


def _summary(data):
    window = data["range"]
    start = window["start"]
    last = datetime.fromisoformat(window["end_exclusive"]) - timedelta(seconds=1)
    span = f'{start[:10]} 至 {last.date()}' if start else f'截至 {last.date()}'
    if start and start[:10] == str(last.date()):
        span = start[:10]
    notes = [span, f'共 {data["count"]} 条']
    if data["count"] != data["total"]:
        notes.append(f'范围内匹配 {data["total"]} 条')
    if data["skipped"]:
        notes.append(f'{data["skipped"]} 条记录无法解析')
    return "  ·  ".join(notes)


def _label(post):
    count = len(post["attachments"])
    if post["type"] == "图片" and count and not post["attachments"][0].get("unlisted"):
        return f'{count} 张图片'
    return post["type"]


def _card(post):
    return "\n".join(dict.fromkeys(post[k] for k in ("title", "description", "source")
                                   if post.get(k) and post[k] != post["body"]))


def _replies(post):
    for reply in post.get("comments", []):
        name = reply["name"]
        if reply.get("reply_to"):
            name += " 回复 " + reply["reply_to"]
        yield name, reply["body"]


def _counts(post):
    status = post["interaction_status"]
    likes = "点赞未记录" if status["likes"] == "not_recorded" else f'{post["like_count"]} 赞'
    comments = "评论未记录" if status["comments"] == "not_recorded" else f'{post["comment_count"]} 条评论'
    return f"{likes}  ·  {comments}"


def _warnings(post):
    if post.get("retained"):
        yield "本次未读到，保留上次记录"
    if post["type"] == "其他":
        yield "动态类型未识别"
    for field, name in (("likes", "点赞"), ("comments", "评论")):
        status = post["interaction_status"][field]
        if status == "partial":
            yield f"{name}列表不完整"
        elif status == "retained":
            yield f"{name}沿用上次记录"


def _report_lines(data):
    coverage = data["coverage"]
    sync = data.get("sync")
    if sync:
        yield (f'新增 {sync["added"]} 条，更新 {sync["updated"]} 条，未变 {sync["unchanged"]} 条，'
               f'本次未读到 {sync["retained"]} 条')
    if coverage["media_slots"]:
        labels = moments_media.LABELS
        yield "媒体  " + "，".join(f"{labels.get(k, k)} {v}" for k, v in coverage["media"].items())
    for field, name in (("likes", "点赞"), ("comments", "评论")):
        counts = coverage["interaction_lists"][field]
        yield (f'{name}列表  有记录 {counts.get("present", 0)} 条，未记录 {counts.get("not_recorded", 0)} 条，'
               f'不完整 {counts.get("partial", 0)} 条，沿用上次 {counts.get("retained", 0)} 条')
    yield f'本次扫描无法解析 {data["skipped"]} 条。未记录的互动数量无法确认。'


def text_view(data):
    lines = ["=== 微信朋友圈 ===", _summary(data), data["notice"], *_report_lines(data)]
    for post in data["moments"]:
        local_time = post["published_at"][:19].replace("T", " ")
        lines.extend(["", f'[{local_time}] {post["author"]["name"]} [{_label(post)}]'])
        lines.extend(filter(None, (post["body"], _card(post), post.get("location"), _counts(post))))
        lines.extend(_warnings(post))
        for slot in post["attachments"]:
            lines.append(moments_media.LABELS.get(slot.get("status", "not_requested"), "待核对"))
        if post.get("likes"):
            lines.append("点赞  " + "、".join(post["likes"]))
        lines.extend(f"  {name}  {body}" for name, body in _replies(post))
    if data.get("next_cursor"):
        lines.append(f'\n下一页 --cursor {data["next_cursor"]}')
    return "\n".join(lines)


_STYLE = """
*{box-sizing:border-box} [hidden]{display:none!important}
body{margin:0;background:#f6f8f6;color:#1a302c;font:16px/1.65 system-ui,"PingFang SC","Microsoft YaHei",sans-serif}
main{width:min(920px,94%);margin:0 auto;padding:44px 0 72px}
header,.line,.filters,footer{display:flex;align-items:center;gap:12px}
h1{display:flex;align-items:center;gap:13px;font-size:32px;letter-spacing:.04em;margin:0}
.mark{display:block;width:34px;height:34px;border-radius:50%;background:conic-gradient(#136f61,#54bd99,#e6b85c,#ef8b63,#136f61);mask:radial-gradient(transparent 26%,black 29%)}
.badge{font-size:12px;padding:3px 10px;border-radius:2em;background:#e0efe7;color:#22644d}
.summary{margin:7px 0 18px;color:#536a62;font-size:14px}
.filters{position:sticky;top:0;z-index:1;background:#f6f8f6f5;border-block:1px solid #dfe6e1;padding:14px 0;gap:8px}
input,select,button{font:inherit;color:inherit;font-size:15px;min-width:0;max-width:100%;border:1px solid #d8e2dc;border-radius:9px;background:white;height:42px;padding:0 12px}
input{flex:1 1 40%}select{flex:0 1 22%;cursor:pointer}button{cursor:pointer;border-color:#176854;background:#176854;color:white;white-space:nowrap}
button:hover{background:#124e40}:focus-visible{outline:3px solid #4ea28f;outline-offset:2px}
aside{display:flex;justify-content:space-between;gap:16px;color:#62766f;font-size:13px;margin:13px 0 6px}
output{white-space:nowrap;color:#176854}
section{display:grid;grid-template-columns:140px minmax(0,1fr);padding-top:20px}
h2{font-weight:600;margin:0;font-size:19px;align-self:start;position:sticky;top:90px}
h2 small{display:block;color:#60756b;font-size:13px;font-weight:400;letter-spacing:.06em}
article{background:#fff;border:1px solid #e0e7e2;border-radius:16px;padding:22px 26px;margin-bottom:15px;overflow-wrap:anywhere}
.line{line-height:1.45;gap:10px}.name{color:#145b50;font-size:16px}.avatar{display:grid;place-items:center;flex:none;width:38px;height:38px;border-radius:13px;background:#e2f1e9;color:#176554;font-weight:600}
.t1{background:#edf0fc;color:#545992}.t2{background:#fff1dc;color:#785625}.t3{background:#fceeea;color:#8b5148}
time{color:#687973;font-variant-numeric:tabular-nums;font-size:13px;white-space:nowrap}
.tag{margin-left:auto;color:#5d7468;font-size:13px;white-space:nowrap}
p,blockquote,.reply{white-space:pre-wrap;margin:15px 0 0}
blockquote{background:#f4f7f5;border-left:3px solid #80ad9c;padding:10px 15px;font-size:15px}
.place,.missing{font-size:13px;color:#5f746d;margin-top:10px}.place{color:#356f64}
footer{margin-top:14px;color:#5f706b;font-size:13px}
details{margin-top:15px;border-top:1px solid #edf1ee;padding-top:11px;font-size:14px}
summary{cursor:pointer;color:#526d63;font-size:13px}.reply{margin-top:6px}.reply b{font-weight:550;color:#226459}
img,video{display:block;max-width:100%;height:auto;max-height:70vh;border-radius:10px;margin-top:12px}
#empty{color:#5e716b;text-align:center;padding:3rem 0}
.coverage{margin:12px 0 0;padding:10px 14px;border:1px solid #dfe6e1;border-radius:10px;background:#fff;color:#526d63}
.coverage summary{font-weight:600;color:#176854}.coverage div{margin-top:5px}
.notice{font-size:13px;color:#855722;background:#fff5e7;border-radius:8px;margin-top:10px;padding:6px 10px}
.check{display:flex;align-items:center;gap:6px;white-space:nowrap;font-size:13px}
.check input{height:16px;flex:none;accent-color:#176854}
@media(max-width:680px){
main{width:92%;padding-top:20px}h1{font-size:26px}.mark{width:28px;height:28px}
.filters{flex-wrap:wrap;padding:10px 0}input{flex-basis:100%}select{flex:1 1 28%}
section{display:block;padding-top:13px}h2{position:static;display:flex;gap:10px;align-items:center;margin-bottom:10px;font-size:17px}
article{padding:17px}.line{gap:8px}.summary{margin-bottom:12px}
}
@media print{.filters,output{display:none}section{display:block}article{break-inside:avoid}h2{position:static}}
"""

_SCRIPT = """
const byId = id => document.getElementById(id);
const groups = Array.from(document.querySelectorAll('section'));
const rows = Array.from(document.querySelectorAll('article'), el => [el, el.textContent.toLowerCase()]);
function filter() {
  const query = byId('search').value.trim().toLowerCase();
  const author = byId('author').value;
  const kind = byId('type').value;
  const review = byId('review').checked;
  let count = 0;
  for (const [el, text] of rows) {
    el.hidden = !text.includes(query) || !!(author && author !== el.dataset.author)
                || !!(kind && kind !== el.dataset.type) || (review && !el.dataset.review);
    if (!el.hidden) count++;
  }
  for (const group of groups) group.hidden = !group.querySelector('article:not([hidden])');
  byId('count').textContent = count + ' / ' + rows.length + ' 条';
  byId('empty').hidden = count > 0;
}
byId('filters').addEventListener('input', filter);
byId('review').addEventListener('change', filter);
byId('clear').addEventListener('click', () => {
  for (const id of ['search', 'author', 'type']) byId(id).value = '';
  byId('review').checked = false;
  filter();
});
filter();
"""


def _assets(post, paths, root):
    missing = Counter()
    for slot in post["attachments"]:
        if slot["id"] in paths:
            yield from media_markup(slot["kind"], paths[slot["id"]], inline_root=root, label="朋友圈")
        else:
            missing[slot["status"]] += 1
    if missing:
        reasons = "，".join(f"{moments_media.LABELS.get(k, '未识别')} {v}" for k, v in missing.items())
        yield f'<div class="missing">{sum(missing.values())} 个媒体文件未嵌入（{reasons}）</div>'


def _article(post, mapping, root):
    author = post["author"]
    stamp = post["published_at"]
    tone = int(author["id"][-1], 16) % 4
    warnings = list(_warnings(post))
    review = warnings or any(s["status"] not in ("resolved", "not_requested") for s in post["attachments"])
    marker = ' data-review="yes"' if review else ""
    yield (f'<article data-author="{escape(author["id"])}" data-type="{escape(post["type"])}"{marker}>'
           f'<div class="line"><span class="avatar t{tone}" aria-hidden="true">{escape(author["name"][:1])}</span>'
           f'<b class="name">{escape(author["name"])}</b><time datetime="{escape(stamp)}">{stamp[11:16]}</time>'
           f'<span class="tag">{escape(_label(post))}</span></div>')
    if warnings:
        yield '<div class="notice">' + " · ".join(warnings) + "</div>"
    if post["body"]:
        yield f'<p>{escape(post["body"])}</p>'
    card = _card(post)
    if card:
        yield f'<blockquote>{escape(card)}</blockquote>'
    yield from _assets(post, mapping, root)
    if post.get("location"):
        yield f'<div class="place">⌖ {escape(post["location"])}</div>'
    if post.get("likes") or post.get("comments"):
        yield f'<details open><summary>{_counts(post)}</summary>'
        if post["likes"]:
            yield '<div class="reply"><b>点赞</b>  ' + escape("、".join(post["likes"])) + '</div>'
        for name, body in _replies(post):
            yield f'<div class="reply"><b>{escape(name)}</b>  {escape(body)}</div>'
        yield '</details>'
    elif post["like_count"] or post["comment_count"]:
        yield f'<footer>{_counts(post)}</footer>'
    yield '</article>\n'


def _html(data, mapping, root):
    digest = base64.b64encode(hashlib.sha256(_SCRIPT.encode()).digest()).decode()
    yield f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="generator" content="WeChat Moments">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; base-uri 'none'; form-action 'none'; img-src data:; media-src data:; style-src 'unsafe-inline'; script-src 'sha256-{digest}'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>朋友圈 · 离线阅读</title><style>{_STYLE}</style></head><body><main>
<header><h1><span class="mark" aria-hidden="true"></span>朋友圈</h1><span class="badge">离线阅读</span></header>
<div class="summary">{escape(_summary(data))}</div>
<div id="filters" class="filters" role="search">
<input type="search" id="search" placeholder="搜索动态、作者或已导出的评论" aria-label="搜索">
<select id="author" aria-label="作者"><option value="">全部作者</option>"""
    authors = {}
    for post in data["moments"]:
        authors.setdefault(post["author"]["id"], post["author"]["name"])
    duplicates = Counter(authors.values())
    for key, name in sorted(authors.items(), key=lambda pair: pair[1]):
        if duplicates[name] > 1:
            name = f"{name} · {key[-6:]}"
        yield f'<option value="{escape(key)}">{escape(name)}</option>'
    yield '</select><select id="type" aria-label="类型"><option value="">全部类型</option>'
    for kind in sorted({p["type"] for p in data["moments"]}):
        yield f'<option>{escape(kind)}</option>'
    yield ('</select><button id="clear" type="button">重置</button></div>'
           f'<aside><span>{escape(data["notice"])}</span><output id="count" aria-live="polite"></output></aside>'
           '<label class="check"><input type="checkbox" id="review">只看待核对的动态</label>'
           '<details class="coverage"><summary>归档与完整性报告</summary>')
    for line in _report_lines(data):
        yield f"<div>{escape(line)}</div>"
    yield '</details><div id="empty" hidden>没有符合条件的动态</div>'
    current = None
    for post in data["moments"]:
        day = date.fromisoformat(post["published_at"][:10])
        if day != current:
            if current:
                yield '</div></section>\n'
            weekday = "一二三四五六日"[day.weekday()]
            yield (f'<section><h2>{day.month}月{day.day}日'
                   f'<small>{day.year} · 星期{weekday}</small></h2><div>')
            current = day
        yield from _article(post, mapping, root)
    if current:
        yield '</div></section>'
    yield f'</main><script>{_SCRIPT}</script></body></html>\n'


def _report(data, context):
    """No post bodies, participant names, access URLs or absolute paths in the report."""
    return {
        "schema_version": 1, "source": data["source"], "kind": "coverage", "notice": data["notice"],
        "range": data["range"], "scan_range": data.get("scan_range", data["range"]),
        "summary": data["coverage"], "cache_scan": data.get("cache_scan", {}),
        "sync": data.get("sync"), "unparsed": context.get("unparsed", []),
        "posts": [
            {"id": post["id"], "type": post["type"], "warnings": list(_warnings(post)),
             "interaction_status": post["interaction_status"],
             "media": [{k: slot[k] for k in ("id", "kind", "status", "source") if k in slot}
                       for slot in post["attachments"]]}
            for post in data["moments"]
        ],
    }


def _write(path, data, paths=None, root=None):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as out:
            if path.suffix.lower() == ".json":
                json.dump(data, out, ensure_ascii=False, indent=2)
                out.write("\n")
            elif path.suffix.lower() == ".txt":
                out.write(text_view(data) + "\n")
            else:
                out.writelines(_html(data, paths, root))
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def write_export(data, path=None, media_map=None, *, context=None, mode=None, max_mb=100,
                 archive=None, delta=None, report=None):
    """Refresh an opt-in archive and/or create new files for this export."""
    path, archive, delta, report = (Path(p).expanduser().absolute() if p else None
                                    for p in (path, archive, delta, report))
    if path and path.suffix.lower() not in (".html", ".htm", ".json", ".txt"):
        raise ValueError("invalid_format")
    if archive and (not context or "scope" not in context):
        raise ValueError("missing_scope")
    if delta and not archive:
        raise ValueError("missing_archive")
    if any(p and p.suffix.lower() != ".json" for p in (archive, delta, report)):
        raise ValueError("invalid_format")
    targets = [p for p in (path, archive, delta, report) if p]
    if not targets or len({p.resolve() for p in targets}) != len(targets):
        raise ValueError("duplicate_paths")
    for target in (path, report, delta):
        if target and os.path.lexists(target):
            raise FileExistsError
    context = context or {}
    persistent = archive or (path if path and path.suffix.lower() == ".json" else None)
    store = persistent.with_name(persistent.name + ".assets-moments") if persistent else None
    with moments_history.updating(archive, data, context.get("scope"), mode) as previous, TemporaryDirectory() as temp:
        root = Path(temp)
        saved = moments_history.merge(data, previous) if archive else {}
        paths = moments_media.prepare(data, root / "assets", refs=context.get("refs", {}),
                                      mapping=media_map or {}, mode=mode, max_mb=max_mb, saved=saved, store=store)
        if persistent:
            moments_history.persist_assets(data, root, paths, store, reuse=previous is not None)
        data["coverage"] = moments.coverage(data)
        if archive:
            changes = moments_history.changes(data, previous)
        if path:
            snapshot = data.copy()
            if archive and path.suffix.lower() == ".json":
                moments_history.persist_assets(snapshot, root, paths, path.with_name(path.name + ".assets-moments"))
            _write(path, snapshot, paths, root)
        if report:
            _write(report, _report(data, context))
        if delta:
            moments_history.persist_assets(changes, root, paths, delta.with_name(delta.name + ".assets-moments"))
            _write(delta, changes)
