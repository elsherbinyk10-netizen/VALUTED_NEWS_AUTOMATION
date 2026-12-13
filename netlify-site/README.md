# VALUTED NEWS — Netlify portal

This is a separate static news-discovery site kept alongside the existing Shopify automation at the repository root. It does not replace or modify the Shopify workflow.

## Deploy on Netlify
- Import this GitHub repository into Netlify.
- Set **Base directory** to `netlify-site`.
- Build command: `pip install -r requirements.txt && python generate_news.py`
- Publish directory: `public` (relative to the base directory).
- Netlify reads `netlify.toml` in this folder when the base directory is selected.

## Daily refresh
The root workflow `.github/workflows/netlify-news-refresh.yml` runs daily at 05:15 UTC, fetches public RSS feeds from BBC, NPR, The Guardian, Al Jazeera and NASA, regenerates `public/`, and commits changed output. Netlify can redeploy on that GitHub push.

## Editorial and copyright note
This site displays attributed headlines and short feed excerpts only, with links to the original publisher. It does not reproduce full articles or third-party images. Check each publisher's feed terms and permissions before commercial use. Automated aggregation is not independent fact-checking; review sensitive or high-impact stories.

## Domain
The generator is configured for `https://valutednews.com`. Confirm the domain is registered and point its DNS to Netlify before launch. Change `DOMAIN` in `generate_news.py` if using another domain.
