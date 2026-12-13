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

## Domain and deployment settings
The generator defaults to `https://valutednews.com`. Set the Netlify environment variable `SITE_URL` to your registered canonical HTTPS domain if it differs. Point that domain's DNS to Netlify before launch.

## Site features and privacy
The homepage includes responsive headline cards and client-side headline search. Security headers are configured in `netlify.toml`. This build does not include third-party advertising scripts, analytics, or tracking pixels. Review feed terms and the privacy notice before launch or monetization.
