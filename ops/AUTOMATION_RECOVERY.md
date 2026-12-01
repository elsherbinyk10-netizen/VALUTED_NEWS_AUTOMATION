# VALUTED NEWS automation backup and recovery

## Purpose
This repository is the source of truth for the VALUTED NEWS publisher. Shopify theme edits, theme duplication, theme publishing, navigation edits, and changes to other Shopify stores do not control this GitHub Actions automation.

## Locked destination
See `ops/automation-lock.json`. Production publishing must target:
- Store: `5xd8ae-md.myshopify.com`
- Public domain: `valutednews.com`
- Blog: `VALUTED NEWS`
- Blog GID: `gid://shopify/Blog/107387158765`

The workflow performs a preflight against the live Shopify shop and blog before it runs the collector. A mismatch must stop the run; do not weaken or remove this check.

## Backup contents
- Workflow source: `.github/workflows/news-collector.yml`
- Worker and quality gates: `news_worker.py`, `article_quality.py`, `image_quality.py`, `publisher_video.py`, `official_channel_video.py`
- Feed configuration: `feeds.json`
- Duplicate/publishing history: `data/processed.json`
- Video audit history: `data/video_backfill.json`
- Locked site identity and schedule: `ops/automation-lock.json`

These files are version-controlled in Git. Restore a deleted or damaged file from Git history rather than rebuilding it manually.

## Credentials are deliberately not backed up here
Keep Shopify credentials only in GitHub repository Actions secrets. Required secrets: `SHOPIFY_STORE_DOMAIN`, `SHOPIFY_API_KEY`, `SHOPIFY_API_SECRET`. Required Actions variables are listed in `ops/automation-lock.json` and the repository README. Never commit tokens, API secrets, or private keys.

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
