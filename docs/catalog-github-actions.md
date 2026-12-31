# GitHub Actions — daily workflow

The [daily workflow](../.github/workflows/orchestration.yml) runs the Airtable production orchestrator (`python -m catalog_parser`): editor assignment, Drive media mixing, and catalog ingest from Google Sheets. A parallel job prepares quote translations (English → Bulgarian Ready/AI text) for the current and next month. That job runs on **full** daily runs and when **mode** is `quotes` (quote prep only). It is skipped for **ingest-only** and **dry_run** catalog runs. When quote prep adds or updates quote rows, it emails `NOTIFY_EMAIL` (same SMTP secrets as other catalog alerts). Humans update **Status** and translated fields in Airtable; the bot does not read or write comments. Combined media cleanup runs in the **publish** workflow after a video is successfully published. The catalog job has a **90-minute** timeout so a hung run is cancelled instead of sitting for hours.

## Schedule and timezone

GitHub Actions **always runs `cron` in UTC**. You **cannot** put the schedule time in an environment variable or secret — the expression must be a literal string in the workflow file.

| Local time (UTC+3) | UTC cron minute/hour | Workflow line |
|------------------|----------------------|---------------|
| Midnight         | `0 21 * * *`         | Default in repo |
| 06:00            | `0 3 * * *`          | Edit `.github/workflows/orchestration.yml` |

To change the run time, edit the `cron:` line and push. Use [crontab.guru](https://crontab.guru/#0_21_*_*_*) to validate expressions (remember: UTC, not your local zone).

### External scheduler (recommended for on-time runs)

GitHub's built-in `schedule` event can slip by hours during peak traffic. For reliable midnight (or any fixed local time), use an external cron service to call the GitHub API and trigger `workflow_dispatch`.

[cron-job.org](https://cron-job.org) is free and supports time zones, so you can schedule **00:00 Europe/Sofia** directly instead of converting to UTC.

#### 1. Create a GitHub token

**Settings → Developer settings → Personal access tokens**

| Token type | Permissions |
|------------|-------------|
| Fine-grained | Repository access: this repo only. **Actions: Read and write**, **Contents: Read**. |
| Classic | Scope: **`repo`** (private repo) or **`public_repo`** (public only). |

Copy the token once (`ghp_...` or `github_pat_...`). Store it only in cron-job.org — do not commit it.

#### 2. Verify the API call locally (dry run)

Replace `OWNER`, `REPO`, and `YOUR_TOKEN`. This repo's default branch is **`master`** (not `main`).

```powershell
$headers = @{
  Authorization = "Bearer YOUR_TOKEN"
  Accept        = "application/vnd.github+json"
  "X-GitHub-Api-Version" = "2022-11-28"
}
$body = @{
  ref = "master"
  inputs = @{ dry_run = "true" }
} | ConvertTo-Json

Invoke-RestMethod `
  -Method POST `
  -Uri "https://api.github.com/repos/OWNER/REPO/actions/workflows/orchestration.yml/dispatches" `
  -Headers $headers `
  -Body $body `
  -ContentType "application/json"
```

Expected: HTTP **204 No Content** (empty response). Then open **Actions → Orchestration** — a new run should appear within seconds, triggered by `workflow_dispatch`, with **dry_run** enabled.

#### 3. Create the cron-job.org job

1. Sign up at [cron-job.org](https://console.cron-job.org/signup).
2. **Cronjobs → Create cronjob**.
3. **Title:** `catalog daily workflow`
4. **URL:** `https://api.github.com/repos/OWNER/REPO/actions/workflows/orchestration.yml/dispatches`
5. **Schedule:** enable **Custom** → crontab `0 0 * * *` → **Time zone: Europe/Sofia** (midnight local).
6. **Request method:** `POST`
7. **Request body** (JSON):

```json
{
  "ref": "master",
  "inputs": {
    "dry_run": "true"
  }
}
```

8. **Headers** (add each separately):

| Name | Value |
|------|-------|
| `Authorization` | `Bearer YOUR_TOKEN` |
| `Accept` | `application/vnd.github+json` |
| `X-GitHub-Api-Version` | `2022-11-28` |
| `Content-Type` | `application/json` |

9. Save, then click **Run now** to test immediately.

#### 4. Confirm, then go live

1. In GitHub Actions, confirm the run starts within ~10 seconds of **Run now** (not hours later).
2. Check logs: dry run should print planned actions without writing to Airtable/Drive.
3. In cron-job.org, change `"dry_run": "true"` → `"false"`.
4. **Disable the GitHub `schedule` block** in `.github/workflows/orchestration.yml` so you do not get two runs per night (external cron + GitHub cron). Keep `workflow_dispatch` for manual runs.

#### 5. Optional: remove GitHub schedule in git

Comment out or delete the `schedule:` block:

```yaml
on:
  # schedule:
  #   - cron: "0 21 * * *"   # replaced by cron-job.org → workflow_dispatch
  workflow_dispatch:
    ...
```

Push to the branch cron-job uses in `"ref"` (`master` for this repo).

## Turning automatic runs on or off

| Method | Effect |
|--------|--------|
| **Actions → workflow name → Disable workflow** | Stops all triggers (schedule and manual) until re-enabled in the UI. |
| **Remove the `schedule:` block** | Permanent opt-out in git; only `workflow_dispatch` remains. |
| **Settings → Actions → Disable actions** | Disables every workflow in the repository. |

### Manual run

**Actions → Orchestration → Run workflow**

- **mode `full`** (default) — editor assignment, mixing, ingest, quote translation prep, and the rest of the daily orchestrator.
  - Leave **dry_run** unchecked for a real run.
  - Check **dry_run** to print planned actions without writing to Airtable or Drive. Quote prep is skipped.
- **mode `quotes`** — prepare quote translations only (current and next month). Does not run the catalog orchestrator.
- **mode `ingest`** — ingest catalog rows without running the daily orchestrator. Skips assignment, mixing, quote prep, HappyScribe watch, and workflow-state uploads. Before ingest it restores `backups/airtable-archive-titles.json` from the newest `workflow-state` artifact so archive duplicate checks reuse that cache. It does not upload a new artifact.
  - **video_type** — `Reel`, `Short`, or `Video`
  - **count** — how many rows to ingest (default `4`) with Status **`1. To do`** and no translator. If this is not a positive integer, it is treated as a catalog **title**: ingest that one row of the selected type with Translator **High Priority** and Status **`1. To do`**. Duplicate, Smartcat, mix, duration, and other ingest checks still apply.
  - **dry_run** — preview eligible rows without writing to Airtable

Local equivalent:

```powershell
python -m catalog_parser ingest --unassigned --type reel --count 4
python -m catalog_parser ingest --unassigned --type video --title "Exact Catalog Title"
```

Ingest reads the catalog spreadsheet id from `config/workflow_config.json` (`catalog_id`). It reads the **English** tab.

## Airtable backups and status history

Each orchestrator run writes a full-table JSON snapshot to `output/backups/`:

- `airtable-YYYY-MM-DD.json` — dated backup for that run day
- `airtable-latest.json` — most recent backup (used as the baseline for the next run's status diff)
- `airtable-previous.json` — copy of the prior `airtable-latest.json` before each run

Status changes between daily snapshots are appended to `output/workflow/status_history.json`. This file powers the weekly report and requires **no extra Airtable API calls**. Last-assigned dates for idle-editor ingest are stored in `output/workflow/editor_last_assigned.json`.

On GitHub Actions, the daily workflow:

1. Restores `workflow-state` from the **newest unexpired GitHub artifact** of that name (not from `gh run list --status=success`, which can page past recent runs). Ingest-only successes are skipped because they do not upload `workflow-state`. The restore step logs each candidate run id / URL / `createdAt`. If that artifact's Airtable `fetched_at` does not match the run — for example a failed run re-uploaded the previous snapshot — restore skips it and tries the next artifact. It fails the job only when no candidate matches, or when every remaining artifact is older than 72 hours.
2. Runs the orchestrator and appends any new status events.
3. Uploads `airtable-latest.json`, `status_history.json`, and `editor_last_assigned.json` as artifacts **only if restore succeeded** (so a failed restore cannot publish a truncated history).

`actions/upload-artifact@v4` strips the common `output/` prefix from uploaded paths, so restore looks under both `backups/…` / `workflow/…` and legacy `output/backups/…` / `output/workflow/…`.

Download artifacts from the workflow run page under **Artifacts**.

Restore locally:

```powershell
# Preview differences
python scripts/catalog/restore_airtable_backup.py --backup path\to\airtable-latest.json

# Apply field updates and recreate missing records
python scripts/catalog/restore_airtable_backup.py --backup path\to\airtable-latest.json --apply
```

`--delete-missing --confirm-delete` can remove live records that are not in the backup. Use only when you intentionally want the backup to be the full source of truth.

## Repository secrets

Configure under **Settings → Secrets and variables → Actions → Secrets**.

### Required

| Secret | Description |
|--------|-------------|
| `AIRTABLE_TOKEN` | [Airtable personal access token](https://airtable.com/create/tokens) with `data.records:read` and `data.records:write` on the target base. Comment scopes are not required.
| `GOOGLE_SERVICE_ACCOUNT_JSON` | Full service account key JSON (single line is fine). The service account must have access to the catalog sheet, video folders, Docs/Word files in those folders, and the output folder. |
| `TRANSLATION_API_KEY` | API key for the catalog RAG translator (Anthropic or OpenAI, matching the provider in `TRANSLATION_JSON`). Unset: skip AI translation. |

### Archive duplicate checks during ingest

Ingest skips a catalog row when its title (for that type), video folder, original video name, or original video link is already in Airtable. Archive bases are included the same way. They are discovered from rows with Status **`7. Archived`** whose Title looks like `2024 archive: https://airtable.com/...`. Older archive tables may not have every current column; a check is skipped only for the archive row that lacks that value. If the table has no Title column, Original Video Name is used as the title. The workflow reads which columns exist from the Airtable schema and requests only those, in one list per archive table.

That identity is cached permanently at `output/backups/airtable-archive-titles.json`. The full daily workflow writes and uploads it. Ingest-only restores that file and does not replace it. A warm cache makes no archive API calls. A title-only cache from before this format is ignored, so the next full run reads each archive table once (one request per 100 records; the extra columns ride on that same request) and writes the new cache. Set `AIRTABLE_ARCHIVE_CACHE_REFRESH=true` to force a refresh, or delete the cache file.

### Repository variables (non-secret config)

These live under **Settings → Secrets and variables → Actions → Variables**:

| Variable | Description |
|----------|-------------|
| `AIRTABLE_URL` | Share URL for the live catalog table, e.g. `https://airtable.com/appbIH4wzW6ZRUnF5/tblji1RaFztkeDn04/viw2Xz3EENcDEmarw`. Base (`app…`) and table (`tbl…`) ids are parsed from it; the view segment is ignored. |
| `TRANSLATION_JSON` | Provider and models. Example: `{"provider":"anthropic","default":{"model":"claude-sonnet-5-5","max_tokens":4096},"caption":{"model":"claude-sonnet-5-6","max_tokens":4096}}`. Provider `none` or an unset value skips AI translation. Unset models use `claude-sonnet-5-5` and caption `claude-sonnet-5-6` for Anthropic, or `gpt-4o-mini` for OpenAI. Caps default to 4096. |
| `WORKFLOW_PROFILES_JSON` | JSON object with `translators`, `editors`, and `timing_editors` arrays (see below). |
| `VIDEO_SCHEDULE_DAYS` | Optional. Positive integer: days from the daily run until the next catalog video. Unset or `1` schedules tomorrow (previous default). `3` publishes a video every third day: the run fills `today + 3` unless another catalog video is already dated in that gap. |
| `DRIVE_URL` | Parent Google Drive folder URL. Combined media, events, overrides, quotes, and thumbnail review use named subfolders (`Combined Media Files`, `Events`, `Overrides`, `Quotes`, `Thumbnails for approval`). SAVE SOIL end cards are `SaveSoilReel.jpeg` / `SaveSoilVideo.jpeg`, Inner Engineering end cards are `InnerEngineeringReel.jpg` / `InnerEngineeringVideo.jpeg`, Sadhguru App end cards are `SadhguruAppReel.jpg` / `SadhguruAppVideo.jpg`, MahaShivRatri end cards are `MahaShivaRatriReel.jpeg` / `MahaShivaRatriVideo.jpg`, and New Year Offer end cards are `NewYearOfferReel.jpeg` / `NewYearOfferVideo.jpeg`, in `Overrides/Images`. Example: `https://drive.google.com/drive/folders/1hJZgKn2MwztFzzd7J3rGuh4xCg3su6cg`. |
| `CANVA_URL` | Parent Canva folder URL. Catalog thumbnails use `Thumbnails/Long videos` and `Thumbnails/Short videos`. Ekadashi posts use the sibling folder `Ekadashi`. Example: `https://www.canva.com/folder/FAHSXg0enw4`. |
| `HAPPYSCRIBE_REVIEW_URL` | Optional. Parent HappyScribe library URL. If set, leftover-folder email watches child folders `Short videos` and `Long videos`; publish also searches the child that matches the video type (Reel/Short → Short videos, Video → Long videos). Unset: skip the email check. Example: `https://www.happyscribe.com/v2/8104266/library/workspace`. |

### Required when ingest runs (web session mode)

Ingest uses Playwright with a saved Smartcat browser session (no company API required). Set:

| Secret | Description |
|--------|-------------|
| `SMARTCAT_STORAGE_STATE_JSON` | Full contents of local `smartcat-state.json` (from `python -m catalog_parser --smartcat-login`). |
| `GMAIL_SMTP_USER` | Gmail address used to send alert emails (e.g. your workspace Gmail). |
| `GMAIL_SMTP_APP_PASSWORD` | [Gmail App Password](https://myaccount.google.com/apppasswords) for that account (not your normal login password). |

Alert emails go to the repository variable `NOTIFY_EMAIL`. Also set:

| Secret | Description |
|--------|-------------|
| `HAPPYSCRIBE_API_KEY` | HappyScribe API key used to check `HAPPYSCRIBE_REVIEW_URL` child folders `Short videos` and `Long videos` for leftover transcriptions (same secret as the publish workflow). Optional; the check is skipped when this secret or `HAPPYSCRIBE_REVIEW_URL` is unset. |

### Optional: Canva thumbnail export during ingest

When package docs include a Canva link, ingest exports that design and uses it as
Airtable **Original Video Thumbnail**.
Uses the **same Canva integration** as publishing (`CANVA_*` secrets →
`credentials/canva-token.json`).

When there is **no Canva link**, ingest looks in the Video Folder for a Photoshop
TN template (``.psd``, Photoshop mime type, or a ``TN_`` file with no suffix).
The size comes from the same package video combined media uses: the vertical
export for a Reel or Short, and the horizontal export for a long-form video.
If an artboard has that orientation, ingest composites the closest one
**including English text** and uploads that JPEG to Airtable **Original Video
Thumbnail**. A 4:5 or 9:16 reel uses the portrait artboard. Drive PSDs are
still used later when generating the translated thumbnail at publish time.

| Secret | Description |
|--------|-------------|
| `CANVA_CLIENT_ID` | Canva Connect integration client id (shared with publish workflow). |
| `CANVA_CLIENT_SECRET` | Canva Connect integration client secret. |
| `CANVA_TOKEN_JSON` | Full contents of `credentials/canva-token.json`. |
| `CANVA_STORAGE_STATE_JSON` | Optional. Full contents of local `canva-state.json` (from `--canva-login` or `--canva-import-session`). Not used by ingest; kept for manual Playwright Canva export. |
| `CONFIG_SYNC_PAT` | Fine-grained GitHub PAT with **Secrets** and **Variables** Read and write on this repo. After CI refreshes the Canva token, the app updates `CANVA_TOKEN_JSON` automatically. |

If Canva OAuth is missing or broken when a package has a Canva design link, ingest
**fails** (do not soft-fallback). If OAuth works but that design is not accessible
to the integration (`permission_denied`), ingest downloads the public
publish-share `/screen` image (the flattened preview you see when opening the
link, no login). That image is uploaded to Airtable **Original Video Thumbnail**.
Files embedded in the share page are individual layers. The largest layer is
often a blank background, so an empty layer is not used as the thumbnail. If
`/screen` is blocked, the workflow retries it in a headless browser
(`CANVA_SHARE_PREVIEW_BROWSER`). If that still fails, ingest queues a **manual
Canva download placeholder** in **Thumbnails for approval** instead of failing
the run. Playwright Canva login (`--canva-login`) stays available for manual
use and is not part of ingest.

### Approved review thumbnails

When ingest finds **no Canva link** and no matching Video Folder PSD, it does
**not** write Original Video Thumbnail to Airtable. If the original-platform thumb
still has the same orientation as the catalog video, the file is uploaded to the Drive
review folder. Standalone ingest sends one
review email per ingest call; the daily orchestrator collects all queued review
items across capacity fills and sends a single digest email for the run. Leftover
**manual Canva** placeholders from older ingest runs stay in that folder until
downloaded by hand.

Each daily orchestrator run first uploads any leftover files in the Drive review folder's **Approved** subfolder into Airtable **Original Video Thumbnail** when that field is still empty (manual approvals). Drive copies are kept for visibility. When **Video caption translated** is empty, the same upload also fills it from the text on the approved image using the ingest caption path — skipped when `TRANSLATION_JSON` provider is `none`, and skipped for manual-Canva placeholders. Approved files must keep the `.review.jpg` filename created by the review queue (for example `Sample Video.review.jpg`).

After that, the same run vision-classifies remaining original-background files in the review folder root:

- **Approve** when the image includes a title/headline overlay. The file is uploaded to Airtable **immediately** (with caption fill as above) and archived into **Approved** on Drive for visibility.
- **Reject** when the image has overlay text that is only subtitle/caption style, or when the background is empty / photo-only. Those files are moved into **Rejected** when that folder already exists. If **Rejected** is missing, they are not uploaded and the folder is not created.
- **Keep** leftover manual Canva download placeholders in **Thumbnails for approval**. New ingest writes these again when API and share-preview both fail for a package design.

Ingest still uploads review-queue files to Drive and sends the review email for visibility. After every ingest (title, count, translator, or editor fill), the same auto-sort runs immediately so titled original backgrounds are approved into Airtable without waiting for a later daily pass. The daily orchestrator still auto-sorts once more at the end of the run for leftover files.

Auto-sort is skipped when `TRANSLATION_JSON` provider is `none` or no translation API key is configured.

Uses the same `GOOGLE_SERVICE_ACCOUNT_JSON` secret as the rest of catalog-parser. The review folder is the `Thumbnails for approval` child of `DRIVE_URL`. Optional: `THUMBNAIL_REVIEW_APPROVED_SUBFOLDER`. Review emails need `GMAIL_SMTP_USER`, `GMAIL_SMTP_APP_PASSWORD`, and `NOTIFY_EMAIL` on the orchestrator / ingest job.

### Captions on Translation done

When the daily orchestrator detects videos that newly entered **Translation done**,
it sends one digest email to `NOTIFY_EMAIL`. A video is included when its status
changed to **Translation done**, and when the row was created already in that
status. Each entry includes the title, the original caption read from **Original
Video Thumbnail**, and **Video caption translated**. Needs the same
`GMAIL_SMTP_*` / `NOTIFY_EMAIL` env as other catalog alerts, plus the translation
API so the original caption can be read from the thumbnail.

### Missing prepared thumbnail on Editing done

When the daily orchestrator detects videos that newly entered **Editing done**
and have an **Original Video Thumbnail** but no matching design/file in the Canva
catalog or Drive override **Thumbnails** folder, it sends one digest email to
`NOTIFY_EMAIL` for all such videos in that run. Each entry includes the title,
translated caption (already on the daily table snapshot), and a Canva design
link and/or Drive **TN template** file link when found (live lookup in the
Video Folder package docs / root images).

### Missing prepared thumbnail on publish schedule

When the daily orchestrator schedules the next video (`VIDEO_SCHEDULE_DAYS`, default tomorrow) and that record has an
**Original Video Thumbnail** but no matching design/file in the Canva catalog
folder or Drive override **Thumbnails** folder, it emails `NOTIFY_EMAIL` with
the title, translated name, and Canva design / Drive TN template links (live
lookup in the Video Folder when available).
Scheduling still proceeds; the email is informational. Needs the same
`GMAIL_SMTP_*` / `NOTIFY_EMAIL` env as other catalog alerts, plus Canva secrets
when checking the Canva catalog.

At **publish** time the same gap is treated as “publish without a translated
thumbnail”: the video still goes out, and `NOTIFY_EMAIL` gets a second notice.
Thumbnails are not generated in the publish workflow; use
`scripts/_generate_thumbnails_from_original.py` offline.

If Synchronization done has no unscheduled video of the needed type (Saturday
**Video**, otherwise **Reel/Short**), the scheduler falls back to **Editing done**
records of that type that have both **Combined Media File** and **Translated
subtitles**. If none of those are available either, it falls back to
**Translation done** of that type with a **Video Folder** and **Translation
resources**, and generates Combined Media File and Translated subtitles before
writing the SG dates. For **Editing done**, publish first looks for a ready
HappyScribe transcription and uses it when present. Only if none is found does
it burn Translated subtitles onto the Combined Media File. **Translation done**
always uses that combined-media burn path (no HappyScribe).

Renew locally (either CLI works — same token file):

```powershell
python -m media_publisher --canva-auth
python -m media_publisher --canva-auth-code <authorization-code>
```

### Authorization checks (Smartcat and Canva)

Before each run, the **Check authorization** step validates **Smartcat** (`SMARTCAT_STORAGE_STATE_JSON`) and, when present, the **Canva Playwright session** (`CANVA_STORAGE_STATE_JSON`). Canva OAuth is not probed there: a no-refresh check cannot prove the refresh token still works.

**Canva** (`CANVA_CLIENT_ID`, `CANVA_CLIENT_SECRET`, `CANVA_TOKEN_JSON`) is refreshed if needed and probed at catalog orchestration start. If that fails, the orchestrator exits before Airtable work.

If the Smartcat check fails:

1. An email is sent via Gmail SMTP with renewal instructions.
2. Later workflow steps are skipped (single job; no duplicate Playwright install).

Python dependencies and Playwright Chromium are cached between runs via `.github/actions/setup-python-env` (pip cache + browser cache keyed on `pyproject.toml`).

WhisperX (`[align]`) is **not** installed on the CI test matrix. The **daily catalog** job installs it every run (`extras: thumbnails,align` and `torch-cpu: true`) so CPU Torch 2.8 comes from `download.pytorch.org` (WhisperX wants `torch~=2.8.0`; latest CPU Torch would be replaced by PyPI’s CUDA 2.8 wheel). Alignment model weights (~360 MB wav2vec2) are downloaded on first `whisperx.load_align_model` in that job; they are not cached between runs.

Renew Smartcat locally:

```powershell
python -m catalog_parser --smartcat-login
```

Then update the `SMARTCAT_STORAGE_STATE_JSON` secret with the new file contents.

Renew the Canva Playwright session locally (optional last export after share-preview). `--canva-login` opens **installed Chrome or Edge**, not bundled Chromium — Google blocks sign-in in automated Chromium. If Google still says the browser is not secure, log in in your **normal** Chrome, export cookies with Cookie-Editor, and import:

```powershell
python -m catalog_parser --canva-login
python -m catalog_parser --canva-login --canva-browser msedge
python -m catalog_parser --canva-import-session canva-cookies.json
```

Then update the `CANVA_STORAGE_STATE_JSON` secret with the new file contents.

Renew Canva OAuth locally:

```powershell
python scripts/_canva_auth_interactive.py
```

When `CONFIG_SYNC_PAT` is set, the script updates the `CANVA_TOKEN_JSON` GitHub secret automatically.

Canva refresh tokens are **single-use** and rotate only after a successful token response. Catalog and publish retry transient token-endpoint failures (HTTP 408, 429, 500, 502, 503, 504, and network errors) up to 5 times with backoff, and they do not retry permanent errors such as `invalid_grant`. The daily authorization check skips Canva. Catalog orchestration refreshes (if needed) and probes Canva once at startup, then syncs `CANVA_TOKEN_JSON` when `CONFIG_SYNC_PAT` is set. Later steps in the same job must keep the rotated on-disk token — they do not rematerialize `CANVA_TOKEN_JSON` from the job-scoped secret after Restore. Avoid overlapping Canva-using workflows (catalog + publish) that could refresh the same secret concurrently.

Test locally:

```powershell
python scripts/catalog/check_authorization.py --skip-smartcat-if-missing --skip-canva
python scripts/catalog/verify_smartcat_session.py
python -m media_publisher --test-canva
python scripts/catalog/send_notification_email.py --subject "test" --body "test message"
```

(`GMAIL_SMTP_USER` and `GMAIL_SMTP_APP_PASSWORD` must be set in the environment for the email test.)

### HappyScribe watch-folder alert

After a successful authorization check, if repository variable `HAPPYSCRIBE_REVIEW_URL` is set, the daily workflow lists transcriptions in its `Short videos` and `Long videos` child folders.

If **any** of those folders is **not empty**, an email is sent to `NOTIFY_EMAIL` with the folder name, item count, titles, and folder links. The check is skipped when `HAPPYSCRIBE_REVIEW_URL` or `HAPPYSCRIBE_API_KEY` is unset. An empty folder or a HappyScribe API error does not fail the catalog orchestrator.

Test locally:

```powershell
python scripts/catalog/check_happyscribe_library.py --skip-if-missing
```

Requires secret `HAPPYSCRIBE_API_KEY` (same as the publish workflow). `HAPPYSCRIBE_REVIEW_URL` is optional; the script exits 0 when it is unset.

### Optional: Smartcat company API (alternative to web session)

If you have a company Smartcat account with API access, you can use API mode instead of `SMARTCAT_STORAGE_STATE_JSON` by setting `SMARTCAT_API=true` in the workflow and these secrets:

| Secret | Description |
|--------|-------------|
| `SMARTCAT_ACCOUNT_ID` | Smartcat company account id (Settings → API). |
| `SMARTCAT_API_KEY` | API key from Settings → API. |

Freelancer Smartcat accounts cannot use API mode.

### `WORKFLOW_PROFILES_JSON` example

Paste as one secret value (minified JSON):

```json
{
  "translators": [
    {
      "name": "Translator Name",
      "weekly_capacity_reels": 30,
      "preferred_video_type": "Reel",
      "preferred_editor": "Editor Name",
      "email": "translator@example.com"
    }
  ],
  "editors": [
    {
      "name": "Editor Name",
      "weekly_capacity_reels": 30,
      "preferred_video_type": "Video",
      "email": "editor@example.com"
    }
  ],
  "timing_editors": [
    {
      "name": "Timing Editor Name",
      "weekly_capacity_reels": 30,
      "preferred_video_type": "Video"
    }
  ]
}
```

Field names must match Airtable **Translator** / **Editor** / **Timing Editor** single-select values. Optional `preferred_video_type` (`Reel` or `Video`) is the same key on translators, editors, and timing editors: it limits that person's autonomous work to one type. Optional translator `preferred_editor` routes that translator's videos to a specific editor (type preference ignored) and those assignments run first in a workflow pass.

Optional `email` on any profile sends one message to that address when the run assigns them work (translator ingest, editor ingest, editor assignment, or timing-editor assignment). Several assignments in the same run are listed in that single message. Profiles without `email` are not notified. The message uses `GMAIL_SMTP_USER` and `GMAIL_SMTP_APP_PASSWORD`. A dry run logs the recipient and does not send.

### Weekly editor assignment (Translation done)

Each **Monday** (Europe/Sofia), the orchestrator assigns every editor a **new** batch equal to `weekly_capacity_reels`, independent of videos still in their queue. Capacity `0` is valid: the person stays in the roster, but that week's autonomous ingest is skipped. If that Monday run is missed, later days do **not** catch up. Work comes from **unassigned** `2. Translation done` rows of the matching `preferred_video_type` (translator `preferred_editor` still wins and ignores type).

When the unassigned pool is short, or has the wrong type, the rest of that week's batch is ingested directly into Translation done, assigned to that editor, with Translator **Sir Translatesalot**. Editors who already received this week's batch are not given another one mid-week even if they finish early.

Last-assigned dates live in `output/workflow/editor_last_assigned.json` (written when a week's fill succeeds) and are restored with the daily `workflow-state` artifact.

## Repository variables (optional)

Variables are non-secret configuration under **Settings → Secrets and variables → Actions → Variables**.

Optional workflow tuning can be passed as **Variables** (or added to the workflow `env:` block) if you extend the workflow file:

| Variable | Default | Purpose |
|----------|---------|---------|
| `VIDEO_TYPE` | `Reel` | Default video type when not driven by workflow rules. |
| `TARGET_LANGUAGE` | `Bulgarian` | Key in `config/languages.json` (alias, country, months). |

Catalog ingest limits (`catalog_id`, `target_reel_to_video_ratio`, `max_video_seconds`, `prioritize_thumbnails`, `prioritize_views`) live in checked-in `config/workflow_config.json`. `prioritize_thumbnails` keeps the preference for SM catalog rows whose `pkgTn` thumbnail mark is present and not `X`. `prioritize_views` scans the highest `ctViews` counts first.

## Google service account setup

1. Create a service account in [Google Cloud Console](https://console.cloud.google.com/) for the same project as your APIs.
2. Enable **Google Sheets API**, **Google Drive API**, and **Google Docs API**.
3. Create a JSON key and store the entire file contents in `GOOGLE_SERVICE_ACCOUNT_JSON`.
4. Share the catalog Google Sheet (`config/workflow_config.json` `catalog_id`) with the service account email (`...@....iam.gserviceaccount.com`) as **Viewer**.
5. Share the `DRIVE_URL` parent folder (and any source video folders outside it) with that email as **Editor**. Combined media writes into `Combined Media Files`. Translated SAVE SOIL stills are `SaveSoilReel.jpeg` (Reels/Shorts) and `SaveSoilVideo.jpeg` (Videos) in `Overrides/Images`. Inner Engineering stills in that same folder are `InnerEngineeringReel.jpg` and `InnerEngineeringVideo.jpeg`. End cards are detected on the package `REF` video when one is present, then applied to the combined file. Miracle of Mind replacements in that same folder are `MiracleOfMindReel.mp4` (Reels/Shorts) and `MiracleOfMindVideo.jpeg` (Videos); a video is used when present, otherwise the still. The end animation is detected the same way, replaced with that overlay, and adds the `Чудото на Ума` playlist. Sadhguru App stills in that same folder are `SadhguruAppReel.jpg` (Reels/Shorts) and `SadhguruAppVideo.jpg` (Videos). That card is detected the same way and adds the `Приложението на Садгуру` playlist. New Year Offer stills in that same folder are `NewYearOfferReel.jpeg` (Reels/Shorts) and `NewYearOfferVideo.jpeg` (Videos). That card is detected the same way, including its dim fade, and replaced in the combined file.

OAuth `credentials.json` / `token.json` are for local development only; CI uses the service account.

## Weekly translation & editing report

The [Reporting workflow](../.github/workflows/reporting.yml) emails a summary every **Monday at 09:00 UTC+3** (06:00 UTC), as part of the daily 06:00 UTC reporting run.

The report covers the **previous calendar week** (Monday 00:00 – Sunday 23:59, UTC+3). It reads `output/workflow/status_history.json` accumulated by daily runs — **no Airtable API calls**.

Daily runs restore the previous `workflow-state` artifact (Airtable backup + status history) before writing a new snapshot. Restore lists unexpired `workflow-state` artifacts newest first, skips the current `github.run_id` and ingest-only successes, and skips an artifact whose backup `fetched_at` does not belong to that run so a failed re-upload cannot block the previous good snapshot. It fails when no remaining artifact matches. `actions/upload-artifact@v4` strips the common `output/` prefix from uploaded paths, so restore looks under both `backups/…` / `workflow/…` and legacy `output/backups/…` / `output/workflow/…`.

- **Translation** — record entered `2. Translation done` without an Editor (Translator field used for attribution)
- **Editing** — record entered `3. Editing done` without Combined Media File (Editor field used for attribution)

If a record jumps from `1. To do` to `3. Editing done` between daily snapshots, translation and editing are credited separately in the same week.

Recipient: repository variable `NOTIFY_EMAIL`.

Uses Gmail SMTP secrets only: `GMAIL_SMTP_USER`, `GMAIL_SMTP_APP_PASSWORD`.

Test locally:

```powershell
python scripts/catalog/send_weekly_work_report.py --dry-run
python scripts/catalog/send_weekly_work_report.py --send
```

## Checklist before first scheduled run

1. Add all required secrets.
2. Run **workflow_dispatch** with **dry_run** checked and confirm planned actions look correct.
3. Run **workflow_dispatch** without dry_run once.
4. Wait for the next scheduled run or adjust the cron time if needed.
