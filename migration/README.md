# Portable Shopify Migration

This repository contains a guarded, repeatable migration tool. It does not change production workflows or switch publishing destinations.

## Commands

```bash
# Export from the source store (creates migration-backup.json)
python migration/shopify_migrate.py backup --profile solepick

# Validate an archive and print a checksum/count report
python migration/shopify_migrate.py verify --profile solepick

# Preview a restore (NO writes)
python migration/shopify_migrate.py restore --profile solepick --archive migration-backup.json

# Apply only after reviewing the dry-run plan
python migration/shopify_migrate.py restore --profile solepick --archive migration-backup.json --apply
```

Use profile `news`, `solepick`, or `beauty`. Each profile has a strict public-domain/store identity lock. Verified Shopify Admin domains: News `5xd8ae-md.myshopify.com`, SolePick `0mxbjk-cz.myshopify.com`, Beauty `zdnann-ir.myshopify.com`.

## Credentials (never commit these)

Source:
- `SHOPIFY_STORE_DOMAIN`
- `SHOPIFY_CLIENT_ID`
- `SHOPIFY_CLIENT_SECRET`

Legacy News aliases are supported for source authentication: `SHOPIFY_API_KEY` and `SHOPIFY_API_SECRET`.

Destination:
- `DEST_SHOPIFY_STORE_DOMAIN`
- `DEST_SHOPIFY_CLIENT_ID`
- `DEST_SHOPIFY_CLIENT_SECRET`

For Beauty, use the separate `BEAUTY_SHOPIFY_STORE_DOMAIN`, `BEAUTY_SHOPIFY_CLIENT_ID`, `BEAUTY_SHOPIFY_CLIENT_SECRET`, `BEAUTY_DEST_SHOPIFY_STORE_DOMAIN`, `BEAUTY_DEST_SHOPIFY_CLIENT_ID`, and `BEAUTY_DEST_SHOPIFY_CLIENT_SECRET` repository secrets. News and SolePick use the standard source/destination secret names. The Shopify app must be installed on each store and granted Admin API access to read/write blogs, articles and pages. The tool exchanges the Client ID/Secret for a short-lived token at runtime and never writes tokens to disk.

## Safety and coverage

- Source public domain and verified Shopify Admin domain are checked against the selected profile before export.
- Source and destination must be different Shopify stores.
- Restore is dry-run unless `--apply` is explicitly supplied.
- Existing article/page handles are skipped, making retries safe and idempotent.
- Blog handles are mapped within the selected profile; cross-store profile mismatch stops. News includes `news` and `hidden-egypt-stories`; SolePick uses `recipes`; Beauty includes `free-beauty-academy` and `beauty-trends`. News profile includes the `news` and `hidden-egypt-stories` blogs; SolePick uses `recipes`; Beauty includes `free-beauty-academy` and `beauty-trends`.
- Archive includes blog articles, pages, SEO fields, publication state, article image URLs/alt text, body HTML and summary.

**Not yet included:** products, customers, orders, inventory, app installations, domains, navigation menus, theme files/settings, scripts, or private media binaries. Public Shopify CDN image URLs are preserved as references; the original store must remain available until the destination is checked. Theme migration must be reviewed separately and must not publish a theme automatically.

After restore, compare counts, inspect representative pages/articles and verify canonicals, redirects and sitemap output before switching any scheduled publisher. Keep the source store and schedules unchanged until that sign-off.


## GitHub Actions runbook
1. Add the source and destination credentials as the repository secrets listed above. Beauty uses its separate `BEAUTY_*` secret names.
2. Run **Actions → Shopify Migration → Run workflow** with operation `backup` and the correct brand profile. Downloaded backup is retained as a workflow artifact for 90 days; note that run's ID.
3. Run the workflow again with operation `restore`, the same profile, and `backup_run_id` set to the backup run ID. Leave `apply=false` first to review the dry-run plan.
4. After reviewing the plan, rerun with `apply=true` to create missing blogs/articles/pages on the destination. Existing handles are skipped.
5. Run with operation `verify` and the same `backup_run_id`. It compares source archive handles against the destination and reports missing blogs, articles, and pages.
6. Keep the source store and its scheduled publishers intact until verification and a separate SEO/theme/media/automation checklist is complete.

The workflow never changes GitHub secrets, scheduled publishing jobs, store domains, or production automation routing automatically. After successful reconciliation, update the destination store credentials in the existing repository secrets yourself; keep the old source credentials and backup until the next normal publishing run is confirmed.
