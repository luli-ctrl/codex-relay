# Codex Relay release notes

## 1.0.0rc10

- Configure an OpenAI-compatible embedding endpoint, API key, model, vector dimensions and optional provider parameters in one project file.
- Separate indexes by configuration, keep legacy vectors readable, and pause automatic uploads when the destination changes.
- Show the configured origin and dimensions in the browser. Never include credentials in status output or portable settings.

## 1.0.0rc9

- Save a project embedding model through the browser or CLI. Keep credentials out of project files and preserve active chat grants.
- Show current and last hook credential presence separately. Offer an explicit fixed-text provider test and include setup instructions in the installation ZIP.

## 1.0.0rc8

- Detect a newer browser page served by an earlier Relay process after an upgrade. Show both versions and restart instructions before loading task controls.

## 1.0.0rc7

- Configure project draft triggers and chat-specific automatic writes and uploads in the local browser. Add optional user-message thresholds and PreCompact triggers.
- Review individual changes, edit proposed wording and lock important memories against updates, deletion and branch merges. Preserve locks in encrypted backups.
- Inspect local embedding coverage and preview missing passages. Send only explicitly selected passages after confirmation.

## 1.0.0rc6

- Keep capturing and searching local follow-ups after a chat hands off its task. Require explicit selection by the active chat to queue follow-ups for main review.
- Check and repair gaps across linked conversations in the CLI and browser. Recheck ownership before writes.
- Construct nested workspace test records with JSON serialization so escaped Windows paths are updated correctly.

## 1.0.0rc5

- Reuse the running project browser. Stop it from the page or with `relay ui --stop`.
- Release the listening port 15 seconds after the last tab closes, with a five-minute fallback for missing heartbeats.

## 1.0.0rc4

- Add `relay ui`, a loopback-only project memory browser with local assets, task and chat navigation, searchable history, citation context and branch relationships.
- Review proposed changes, including uncited inputs, and explicitly approve or discard a batch. Reject stale decisions within the existing write transaction.

## 1.0.0rc3

- Show the first validation failure during draft inspection. Distinguish unknown update or deletion keys from duplicate additions. Invalid batches still require review and revalidation.
- Support desktop branch invitations with an optional `--topic`. Check the issuing chat and complete opening prompt. Preserve manual invitations from earlier releases.
- Check that desktop retries repeat the original delegation.

## 1.0.0rc2

- Recognize the desktop create-thread envelope when accepting a handoff. Verify the source conversation and opening prompt.

## 1.0.0rc1

- Added scoped topic invitations, independent child memory, frozen parent citations, merge previews and conflict handling.
- Added local trace indexing, Git checkpoints, task diagnostics and repeated-handoff tests.
- Added optional encrypted task migration, project setup, an installer and package checks.
- Migrated task and project databases by adding tables on first use. No existing settings are enabled by the migration.

## 0.8.0a1

- Added expiring single-use desktop transfers with live transcript checks, a fixed review boundary and confirmation of takeover.

## 0.7.0a1

- Added local review hints, early draft triggers and opt-in, chat-specific writes for narrowly validated proposals.

## 0.6.0a1

- Added speaker-aware retrieval and opt-in background indexing of subsequent messages.

## 0.5.0a2

- Added local coverage checks, pre-handoff synchronization and optional SiliconFlow retrieval.
