# WeChat Data Export

[![tests](https://github.com/freanocank/wechat-data-export/actions/workflows/tests.yml/badge.svg)](https://github.com/freanocank/wechat-data-export/actions/workflows/tests.yml)
[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)

English | [中文](README_ZH.md)

Search your authorized WeChat 4.x conversations on macOS or Windows, transcribe downloaded voice messages and build an offline HTML archive with selected media. Moments coverage depends on what the device has cached.

[Quick start](#quick-start) · [Export and voice](#export-and-voice) · [Moments](#moments) · [Security model](#security-model)

The CLI works on its own. The [Codex skill](https://developers.openai.com/codex/skills) and [MCP server](https://developers.openai.com/codex/mcp) are optional.

This independent project is unaffiliated with Tencent. It includes local database decryption and components that access client key material. See [access and data handling](SECURITY.md).

The skill ID is `wechat-data-export`. The MCP server still uses `wechat`. Existing installations may keep the `wechat-decrypt` directory.

## What it does

- Lists chats and resolves contact remarks, nicknames, aliases, and group names.
- Reads, searches, summarizes, and measures messages across multiple database shards.
- Classifies pats, recalls, group/friend changes, red packets, payments, calls, pins, and unknown system events.
- Parses music, video links, Channels/live streams, mini programs, files, quotes, and unknown share cards while preserving titles, descriptions, sources, and URLs.
- Shows shared names and places, call status, voice and video durations, sticker descriptions, and immediate entries in merged chats when available.
- Exports a contact and date range without an artificial message-count cap.
- Transcribes downloaded SILK and OPUS_RAW voice messages across the selected account’s media databases. OPUS_RAW requires FFmpeg.
- Diagnoses the installation without exposing raw keys.

```text
macOS:  encrypted WeChat DB ── raw key ── SQLCipher read-only ─┐
                                                               ├─ query.py ── CLI / MCP
Windows: encrypted WeChat DB ── raw key ── private plaintext ──┘             └─ export / voice
```

## Quick start

Clone the repository, then run the setup script from its root.

### macOS

```bash
bash setup.sh
.venv/bin/python scripts/common/doctor.py --json
```

Setup creates an isolated `.venv`, installs SQLCipher and Python dependencies, links the checkout at `$HOME/.agents/skills/wechat-data-export`, and registers the `wechat` stdio MCP server with Codex. Missing keys and local caches are migrated from the legacy `$HOME/.codex/skills/wechat-decrypt` copy without overwriting current files. If the user-skill path points to another checkout, inspect it first and then run `bash setup.sh --upgrade`; the previous path is retained as a timestamped backup.

On macOS, `doctor.py` checks each numbered message and media database in the selected account. If a check fails, the report lists the affected filenames.

Core setup stays lightweight. Install the optional local voice stack only when needed with `bash setup.sh --with-voice`; this installs sizeable ML libraries but not the approximately 3 GB model.

Select `WECHAT_ACCOUNT` for multiple accounts. See [macOS access](references/macos.md).

### Windows

Run `powershell -File setup.ps1`. Set `WECHAT_ACCOUNT` to the selected account directory name and check the installation with `.venv\Scripts\python.exe scripts\common\doctor.py --json`.

If the skill points to another checkout, verify the old location before switching with `powershell -File setup.ps1 -Upgrade`. Existing mirrors stay in place. Select one for read-only queries with `WECHAT_DECRYPTED_DIR`. See [Windows setup](references/windows.md) and [moved data directories](docs/windows-data-root.md).

Install the optional Windows voice stack with `powershell -File setup.ps1 -WithVoice`. Ordinary query and export do not require it.

## Query

Agents should prefer `--json`; omit it for human-readable output.

```bash
.venv/bin/python scripts/common/query.py list --json
.venv/bin/python scripts/common/query.py list --limit 100 --offset 0 --json
.venv/bin/python scripts/common/query.py read "Alice" -d 7 -n 50 --json
.venv/bin/python scripts/common/query.py search "deadline" -d 30 -n 50 --json
.venv/bin/python scripts/common/query.py recent -d 3 -n 100 --json
.venv/bin/python scripts/common/query.py summary -d 3 --json
.venv/bin/python scripts/common/query.py events -e pat -d 30 -n 100 --json
```

Stable event filters are `pat`, `recall`, `group_join`, `group_remove`, `group_leave`, `group_rename`, `group_notice`, `group_admin`, `group_owner`, `group_disband`, `friend_added`, `red_packet`, `payment`, `call`, `chat_pinned`, and `system`. Chinese labels are also accepted.

Type-49 share cards use the same parser in reads, searches, summaries, statistics, and exports. JSON output adds an `app` object with a stable kind, title, description, source, URL, and music/Channels/mini-program metadata. Unknown subtypes preserve common card fields and remain searchable through their local payload.

Search decodes every compressed-text and type-49 candidate in bounded pages, so results are not limited to a fixed recent-card window. It does not create a persistent plaintext search index.

The optional MCP server provides ten tools.

| Tool | Purpose |
|---|---|
| `wechat_list_chats` | List conversations, 100 per page by default; continue with `offset` |
| `wechat_read_chat` | Read one contact or group |
| `wechat_read_moments` | Search cached Moments by author, date, type, keyword, comment or participant. Defaults to 20 posts in seven days, up to 100 per page |
| `wechat_search_messages` | Full-text search |
| `wechat_recent_messages` | Review recent activity |
| `wechat_chat_summary` | Structured recent-chat context |
| `wechat_system_events` | Pats, recalls, group/friend changes, payments, calls, pins, and unknown events |
| `wechat_read_images` | Return images and message metadata for a conversation. Defaults to three messages in seven days, up to ten |
| `wechat_transcribe_voice` | Return local voice transcripts for a conversation. Defaults to ten messages in seven days, up to twenty. No model downloads |
| `wechat_read_received_file` | Find a file by name in the selected account, choose among duplicates by `file_id`, and extract text. Set `export=true` to keep a copy |

Ask a vision-capable client to read recent screenshots. The client receives the images and times directly. Use the HTML export below to keep an archive with text, images and videos. Missing, encrypted and unsupported images return status information. A filename search covers the account's received files and cannot establish the sender. Images, text and transcripts may reach client logs or remote models. See [media tools and dependencies](references/export-transcription.md#mcp-media-tools).

## Moments

```bash
.venv/bin/python scripts/common/query.py moments -d 7 -n 20 --json
.venv/bin/python scripts/common/query.py moments --mine -d 30 --interactions -o ~/moments-self.html
.venv/bin/python scripts/common/query.py moments --author "Alice" --start 2026-10-01 --end 2026-10-31 -k travel -o ~/moments-trip.json
.venv/bin/python scripts/common/query.py moments --kind image --participant "Bob" --comment "next time" -d 30 --json
.venv/bin/python scripts/common/query.py moments --mine -d 30 --interactions --media all --archive ~/moments-history.json --delta ~/moments-change-01.json --report ~/moments-check-01.json -o ~/moments-01.html
```

The timeline covers the selected account's local cache. Posts and reactions can be missing or stale. A Windows mirror needs `db_storage/sns/sns.db`. Choose `--mine` for your own posts or `--author` for a nickname, remark or wxid. Resolve ambiguous names with an exact wxid. Both calendar dates are inclusive. Use `--all` to select the complete local cache explicitly.

Pass `next_cursor` as `--cursor` with the same filters to continue from the previous page's boundary and time window. Legacy `--offset` positions can shift when new posts arrive. Combine `--participant` and `--comment` to find a specific person's comments. With `--interactions`, `-k` also searches comment text.

Choose a new `.html`, `.txt` or `.json` path to export all matches in the selected window. Use `-n` to limit the export. Like and comment counts are included. Add `--interactions` to include names and comments. The standalone HTML reader supports search and filters for author and type. All exported content stays in the file when filtered.

Use `--media images`, `videos` or `all` to match readable cached files by digest. Set `--media-max-mb` to change the 100 MiB per-file default. HTML embeds matched files. Keep the adjacent media directory with each JSON export. Use `--media-map map.json` to provide saved local files for individual attachment IDs. The reader never downloads or decrypts media.

The last command creates or refreshes a private `--archive`. Keep the account, filters, interaction and media options consistent on subsequent runs. Give the optional `--delta`, `--report` and `-o` files fresh names. Each run rechecks posts and reactions in the requested date window and labels retained posts absent from this scan. The delta contains new and updated posts only. The report lists parse failures, media status and interaction coverage by ID. See the [Moments guide](references/export-transcription.md#moments).

## Export and voice

Ordinary text reads preserve the complete message and its line breaks. Query day
windows must be positive integers; result limits accept 1–2000. Ambiguous contact
names return candidates so you can select an exact wxid before reading or exporting.

On Windows, set `WECHAT_DATA_ROOT` to the `xwechat_files` directory when storage has
moved. Extraction, decryption and attachment discovery use that location. Decryption
includes committed WAL pages and authenticates every encrypted page before replacing
an existing snapshot; retry while WeChat is idle if the source changes during capture.
See the [Windows guide](references/windows.md).

Attachment export preserves relative source directories under `docs/`, `videos/`
and `images/`, so same-named files survive. Windows attachments are read from the
original account directory. Add `--with-media` to the chat exporter for a per-message
image manifest and local image links. TXT shows relative paths; `.md` and `.html`
outputs embed supported local images. With FFmpeg installed, compatible static
WXGF files appear as PNG previews. Missing or encrypted originals retain an
explicit status. See the [media-manifest guide](docs/media-manifest-proposal.md).

```bash
.venv/bin/python scripts/common/export_chat.py "Alice" --year 2026 -o ~/Desktop/alice-2026.txt
.venv/bin/python scripts/common/export_chat.py "Alice" --start 2026-01-01 --end 2026-06-30
.venv/bin/python scripts/common/export_chat.py "Alice" --year 2026 --with-media --no-transcribe -o alice.html
.venv/bin/python scripts/common/export_chat.py "Project" --start 2026-12-11 --end 2026-12-12 --format rich-html --no-transcribe -o chat.html
.venv/bin/python scripts/common/export_chat.py "Project" --start 2026-12-11 --end 2026-12-12 --media all --media-sender "Alice" --media-max-mb 20 --single-file --no-transcribe -o review.html
```

Use `rich-html` for an offline view grouped by date with separate quotes and forwarded messages. Choose `--media images`, `videos` or `all` for readable local assets. Add `--single-file` to embed them in HTML, or keep the linked manifest and assets with the page. Use `--format json -o chat.json` for structured records and attachment IDs. Use `--media-map` to specify saved originals including images and videos within a merged forward. See [filters and offline video support](references/export-transcription.md#choose-pictures-and-videos).

If the platform's Whisper large-v3 model is already cached, voice transcription is automatic. Otherwise ordinary export leaves `[Audio]` and does not download a model. Use `--transcribe` only after approving the approximately 3 GB first download, or `--no-transcribe` to disable transcription. See [the export and transcription guide](references/export-transcription.md).

## Security model

- Query backends open databases read-only; SQLite writes are blocked with `query_only`.
- Raw keys are validated, stored with private permissions, ignored by Git, and never echoed by extractors or diagnostics.
- Plaintext databases, exports, derived-key caches, and voice caches use private permissions where supported.
- Transcription runs locally. MCP results may reach host logs or cloud models. All tools are registered by default. Set `WECHAT_MCP_MODE=off` in the server environment and restart the service to disable them.
- `key.txt`, `key_windows.txt`, `decrypted/`, `all_keys.json`, `contacts.json`, and `voice_cache.json` must never be committed.

## Development

Unit tests use synthetic databases and require no personal WeChat data. The Windows extractor tests also execute its embedded JavaScript against synthetic memory using Node.js 22 or newer. Install test dependencies with `python3 -m pip install pytest pycryptodome 'mcp[cli]>=1.30.0,<2'`:

```bash
python3 -m pytest -q
python3 -m compileall -q appmsg.py config.py contacts.py crypto.py db.py message.py server.py scripts/common scripts/windows
bash -n setup.sh scripts/macos/extract_key.sh
.venv/bin/python -c "import asyncio, server; assert len(asyncio.run(server.mcp.list_tools())) == 10"
```

Real-data checks are documented in [e2e/README.md](e2e/README.md). The Skill entrypoint is [SKILL.md](SKILL.md); platform and export details live under `references/` to keep agent context small.

## Contributors and acknowledgments

Thank you to our [code contributors](https://github.com/freanocank/wechat-data-export/graphs/contributors) and everyone who reports issues, suggests improvements, or tests changes. When we merge a community pull request or adopt part of it, we credit the author here, describe their contribution, and link to the original PR.

- [@Allen-CDA](https://github.com/Allen-CDA) diagnosed a key extraction issue in WeChat 4.1.12.55 for Windows and suggested improvements to process detection and handling multiple SHA-512 entry points ([Issue #1](https://github.com/freanocank/wechat-data-export/issues/1)).
- [@Lee-Juntong](https://github.com/Lee-Juntong) preserved complete message text and improved query validation, streaming reads, and chat list pagination ([PR #7](https://github.com/freanocank/wechat-data-export/pull/7), [PR #8](https://github.com/freanocank/wechat-data-export/pull/8), [PR #12](https://github.com/freanocank/wechat-data-export/pull/12), [PR #14](https://github.com/freanocank/wechat-data-export/pull/14)). They also added Windows support for relocated data directories, attachment lookup, SQLCipher page authentication, and committed WAL snapshots ([PR #9](https://github.com/freanocank/wechat-data-export/pull/9), [PR #10](https://github.com/freanocank/wechat-data-export/pull/10), [PR #11](https://github.com/freanocank/wechat-data-export/pull/11), [PR #13](https://github.com/freanocank/wechat-data-export/pull/13)).
- [@ShiTan-677](https://github.com/ShiTan-677) fixed sender identification across database shards, ambiguous contact matches, and overwrites when exporting attachments with the same name ([PR #3](https://github.com/freanocank/wechat-data-export/pull/3), [PR #4](https://github.com/freanocank/wechat-data-export/pull/4), [PR #5](https://github.com/freanocank/wechat-data-export/pull/5)). They also proposed per-message media manifests and image links in exported chats ([Issue #6](https://github.com/freanocank/wechat-data-export/issues/6)).
- [@zeweihan](https://github.com/zeweihan) contributed MCP tools for images, voice transcription and received files in [PR #21](https://github.com/freanocank/wechat-data-export/pull/21). The integration also includes OPUS_RAW support, static WXGF previews, checks for individual database shards and tests.
- [@thomascatlee](https://github.com/thomascatlee) traced a Windows mirror failure to an all-zero page at the 1 GiB boundary and proposed preserving it in [PR #22](https://github.com/freanocank/wechat-data-export/pull/22). The merged fix limits this exception to SQLite’s lock-byte page and handles WAL growth across that boundary.

## License

MITNC-1.0 covers the maintainer’s original work. Upstream code and third-party contributions received under MIT retain their [original terms](THIRD-PARTY-NOTICES.txt).
