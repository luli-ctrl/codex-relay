# Codex Relay

Continue a long Codex conversation in a fresh chat within the same local project. Each chat gets a separate SQLite task. A handoff carries a short reviewable summary. Original text stays searchable by task. Use a branch for independent discussion and merge selected conclusions later.

[中文使用手册](README.md) · [Release notes](CHANGELOG.md)

## Quick install

[Download the 1.0.0rc9 base ZIP](downloads/1.0.0rc9/codex-relay-1.0.0rc9.zip?raw=1) · [Setup guide in Chinese](downloads/1.0.0rc9/QUICKSTART-zh.md) · [SHA-256 checksum](downloads/1.0.0rc9/SHA256SUMS.txt)

Install Python and Codex first. The ZIP includes the installer, Relay and the project skill. Review the four hooks in the target project after setup. Encrypted migration requires the optional portable extra.

## Install from source

Use Python 3.9 or later with SQLite FTS5. From a checkout, run `python install.py --project "/path/to/workspace" --portable`. This creates a private virtual environment under `~/.local/share/codex-relay`, installs a launcher under `~/.local/bin` and sets up only the named project. Add the launcher directory to PATH as needed. Repeat for upgrades. Omit `--portable` for the standard-library-only runtime.

Alternatively install `pipx install ".[portable]"` from the checkout and run `relay setup` in the project. Inspect and trust the four project hooks in Codex, then start a new conversation. Verify with `relay status --check`. Run `relay disable` before uninstalling. This leaves task data in place.

## Local memory browser

Run `relay ui` inside an enabled project. Repeated launches reuse the same project server. Click 关闭服务 in the browser, run `relay ui --stop` from the project or press Ctrl+C in the original terminal to stop it. Normal last-tab closure triggers a 15-second grace period. If the browser crashes or freezes, the server exits about five minutes after its last heartbeat. The no-open mode waits for the first connection indefinitely. Use `relay ui --no-open` to print the private link, `--port 8765` to pick a port, or `relay --task TASK_ID ui` to select the initial task. The browser can switch between all tasks in this project.

Search confirmed memory and indexed chat messages, trace evidence, and navigate parent and child tasks. Lock a memory to prevent changes from proposals and branch merges in this task. Encrypted backups preserve locks. Review changes individually and edit the wording of additions or updates against the original evidence. Submission writes only accepted items and advances the entire batch, including rejected items and uncited messages. Discard the proposal to leave messages pending. Refresh and recheck if the draft, locks or incoming messages changed.

The automation tab (自动化) controls project-wide draft generation and separate permissions for automatic writes and embeddings in the selected task's active chat. Run `relay sync` in that chat before enabling chat-specific features. Reauthorize them after a handoff.

For example, `relay auto on --min-chars 20000 --every-turns 5 --on-change --before-compact` starts an independent Codex job at Stop when pending text reaches 20,000 characters, five user messages accumulate, or local rules flag a change in the next batch. Each user message counts once, even with several annotations. PreCompact can also start a job with pending input. It does not wait for completion. Running or reviewable drafts block duplicates. Running `relay auto on` alone restores the character threshold as the sole trigger.

Check embedding coverage locally by model and role. Preview missing passages in groups of up to eight. All start unchecked. Only explicitly selected and confirmed passages on that page go to SiliconFlow. The UI process needs `SILICONFLOW_API_KEY`. Messages flagged by local privacy filters count toward missing coverage but are excluded from preview. Filters may miss sensitive data. Check each passage before sending. This one-time action leaves automatic uploads unchanged.

The server listens only on 127.0.0.1. Keep the launch link private. Its temporary token is held in tab session storage and a private per-user temporary file for local reuse. Normal shutdown removes the file. Known credential patterns are masked, but screenshots may still contain private information.

### Follow-ups after a handoff

The previous chat continues capturing user and assistant text as local follow-ups. Both chats can search these records. They stay outside the main review stream, embeddings, tool tracing and encrypted exports. In the browser, open 原始对话 and filter by 交接后补充.

Use `relay gaps` to check all conversations linked to the task. Run `relay gaps --repair` to index missing complete lines locally. Unverifiable sessions are reported separately. A repeated repair skips previously captured lines. Only the current owner can use `relay include-followups ID ...` to queue selected full messages for review. Check the source and followup_id before doing so. The selected messages become eligible for normal draft processing and backup.

## Everyday use

- Ask the project Skill to hand off a long conversation to a new chat. To do it manually, run `relay transfer` in the source chat. Resolve pending batches first. Paste the returned prompt as the first message in a new chat in the same project. The destination runs `relay accept CODE`. The code expires in 30 minutes. Confirm takeover with `relay transfer --status`. Use `relay transfer --cancel` to revoke an unclaimed code.
- Use `relay sync`, `relay draft audit`, `relay pending` and `relay draft show` to review coverage and proposed changes. `relay transfer --start-review` sends one batch, context and current memory to Codex. Inspect citations, corrections and omitted user inputs before `relay draft apply TICKET`. For invalid proposals, check `validation_error` in `relay draft show`. Verify missing keys against `relay list` before changing an update into an addition. Only approved memory enters the summary. New assistant notes may still need review after transfer.
- Use `relay list`, `relay show KEY` and `relay search "terms" --role auto` for local evidence. Use `relay branch suggest "topic"` and then `relay branch start --only KEY KEY --topic "discussion goal"`. Use the returned prompt unchanged. Desktop invitations check the issuing chat and the full prompt. In it, `relay branch lookup KEY` resolves the inherited citation. The parent can preview `relay branch merge CHILD --only KEY`. Apply the reviewed selection with the same command plus `--apply REVISION`. Conflicts require a fresh decision. Both chats share workspace files.
- Run `relay checkpoint --repo /path/to/repo` to record Git state. `relay doctor` checks the index, citations, capture and Git drift. It does not establish that every decision still matches the code. `relay trace index` indexes supported tool text and attachment references locally. `relay trace search TEXT` searches them. `relay trace clear` removes the current session's trace rows.

If an upgrade leaves a previous server running, the new page shows both versions and blocks edits. Save work in other tabs, run `relay ui --stop`, then run `relay ui` again.

## Optional SiliconFlow embeddings

Run `relay embedding status` in the project. Use the automation tab or `relay embedding set --model Qwen/Qwen3-Embedding-4B` to set the default for indexing, hybrid queries and future automatic indexing grants. Project setup creates `.codex-relay/embedding.json` with only `provider` and `model`. Explicit model flags override this default. Switching models preserves each separate index and existing grants.

Provide `SILICONFLOW_API_KEY` in the environment of the process that needs it. Restart the UI from that terminal for manual uploads. A separately launched Codex hook may have a different environment. Status reports local key presence and the last project hook observation separately. Only `relay embedding test --send` sends the fixed diagnostic phrase to verify the provider. It may incur a charge and does not include conversation data. Configuration alone enables no uploads.

## Privacy and migration

The project directory `.codex-relay/` contains sensitive plaintext and is ignored by Git by default. Do not commit it or share generated opening prompts. Redaction is incomplete. Keep uploads disabled unless the data is allowed to leave the device.

Project-wide draft generation (`relay auto`), narrow per-chat writes (`relay auto-apply`), per-chat uploads (`relay auto-embed`) and trace collection (`relay trace on`) default to off. Embedding commands use SILICONFLOW_API_KEY. `embed --send` sends selected text. Hybrid searches may send the query. No model is required for normal keyword search.

With the portable extra installed, use a private terminal to run `relay --task TASK backup task.relaypack`. Transfer the encrypted file separately from the passphrase. Restore in a different workspace with `relay restore task.relaypack --as imported`. Verify using `relay --task imported doctor` and `relay --task imported list`. Review pending messages, then use `relay --task imported snapshot` and explicitly resume that local full snapshot in a fresh chat. Restores are independent. Project bindings, permissions, drafts, Git state, tool traces, attachments and raw transcript files are excluded. The archive contains message text, active memory, supporting quotes and cached vectors. There is no password recovery.

## Verify

Run `python -m unittest -v` with the portable extra installed, then `python bench.py`. Build with `python -m build` and check the wheel and source archive with `python scripts/check_dist.py`. Tests use synthetic conversations and offline provider fixtures. The desktop app's actual chat creation, model output quality and Hook trust require separate live validation.
