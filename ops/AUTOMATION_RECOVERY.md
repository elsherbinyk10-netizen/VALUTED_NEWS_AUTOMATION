# VALUTED NEWS automation backup and recovery

## Purpose
This repository is the source of truth for the VALUTED NEWS publisher. Shopify theme edits, theme duplication, theme publishing, navigation edits, and changes to other Shopify stores do not control this GitHub Actions automation.

## Destination and migration-ready configuration
See `ops/automation-lock.json`. The current production store is `5xd8ae-md.myshopify.com`, selected through the GitHub Actions repository variable `SHOPIFY_STORE_DOMAIN`. The public domain is currently `valutednews.com`.

The workflow discovers the target blog by `SHOPIFY_BLOG_TITLE` (default `VALUTED NEWS`) and optional `SHOPIFY_BLOG_HANDLE`; it no longer requires a hard-coded blog GID. Before publishing, it verifies that the Shopify credentials authenticate to the configured store and that exactly one matching blog exists. A mismatch or ambiguous blog must stop the run.

## Future Shopify store migration (no Python edits)
1. Pause the scheduled workflow before switching stores.
2. In this repository's Settings → Secrets and variables → Actions, set the repository variable `SHOPIFY_STORE_DOMAIN` to the new store's exact `name.myshopify.com` domain.
3. Replace repository secrets `SHOPIFY_CLIENT_ID` and `SHOPIFY_CLIENT_SECRET` with the new store's Shopify app credentials. Legacy `SHOPIFY_API_KEY` / `SHOPIFY_API_SECRET` are supported only as fallback.
4. Set `SHOPIFY_BLOG_TITLE` to the destination blog's exact title (default `VALUTED NEWS`). If more than one blog shares that title, set `SHOPIFY_BLOG_HANDLE` too.
5. Run `workflow_dispatch` once. Resume the schedule only after the store and unique blog preflight succeeds and a controlled publishing verification is confirmed.

Changing a theme does not require any of these steps. The new store's domain and app credentials are still required: client ID and secret alone do not identify a Shopify destination.

## Backup contents
- Workflow source: `.github/workflows/news-collector.yml`
- Worker and quality gates: `news_worker.py`, `article_quality.py`, `image_quality.py`, `publisher_video.py`, `official_channel_video.py`
- Feed configuration: `feeds.json`
- Duplicate/publishing history: `data/processed.json`
- Video audit history: `data/video_backfill.json`
- Locked site identity and schedule: `ops/automation-lock.json`

These files are version-controlled in Git. Restore a deleted or damaged file from Git history rather than rebuilding it manually.

## Credentials are deliberately not backed up here
Keep Shopify credentials only in GitHub repository Actions secrets. Required secrets: `SHOPIFY_CLIENT_ID`, `SHOPIFY_CLIENT_SECRET` (legacy API key/secret names remain a fallback). Required variable: `SHOPIFY_STORE_DOMAIN`; blog title/handle are Actions variables. Required Actions variables are listed in `ops/automation-lock.json` and the repository README. Never commit tokens, API secrets, or private keys.

## Recovery after a theme/store change
1. If only a theme was changed, do not change this repository or its Shopify secrets. The publisher is theme-independent.
2. If the Shopify store itself is intentionally migrated, stop automatic publishing first.
3. Update the lock file, GitHub Actions secret/variables, and workflow's expected shop/blog identity together in a reviewed commit.
4. Run the workflow and require the store + blog preflight to pass before enabling normal publishing.
5. Confirm the run's publishing/read-after-write result in Shopify. Never treat a green theme deployment as proof that automation works.

## Restore
Use the GitHub repository history to restore the workflow, worker, feed config, and state files. Preserve `data/processed.json`; replacing it with an empty file can cause duplicate stories. Re-add required secrets/variables from the secure password manager or Shopify app configuration; they cannot be recovered from this repository backup.

## Never
- Point this workflow at SolePick or another VALUTED store.
- Change the blog GID based only on a theme change.
- Delete or reset deduplication state during recovery.
- claim a publish succeeded unless Shopify confirms it.
