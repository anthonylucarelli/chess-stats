# TOTYLacroix blitz stats

A one-page site with the history of my 5-minute (5|0) games on chess.com: rating over time, monthly results, White vs. Black, rating gaps, how games end, time of day, openings and biggest upsets.

## How it updates

`.github/workflows/update.yml` runs every day (and on every push, or by hand from the Actions tab):

1. `scripts/fetch-games.mjs` pulls every game from chess.com's public [Published-Data API](https://www.chess.com/news/view/published-data-api) and writes `site/data/games.json`.
2. `scripts/analyze.py` runs Stockfish (depth 12) over every game it hasn't analyzed yet, newest first, and saves the results to `site/data/analysis.json`. Each run stops starting new games after 45 minutes, so a big backlog is finished over the next runs.
3. Both data files are committed, and the `site/` folder is deployed to GitHub Pages.

No API key is needed; the data is public.

## One-time setup

In the repo, go to **Settings → Pages** and set **Source** to **GitHub Actions**. Then open the **Actions** tab and run **Update chess stats** once (or push any commit).

## Changing it

- Another player or time control: edit `CHESS_USER` / `TIME_CONTROL` in the workflow (`600` is 10-minute rapid, `180` is 3-minute blitz).
- Time zone for the time-of-day chart: `TZ` at the top of the script in `site/index.html`.
- Engine strength: `DEPTH` in the workflow. Changing it re-analyzes every game.
- Run locally: `node scripts/fetch-games.mjs`, `python scripts/analyze.py` (needs Stockfish and `pip install chess`), then serve `site/` with any static server (e.g. `npx serve site`).

GitHub turns off scheduled workflows in a repo with no activity for 60 days. The daily data commit (it always carries a fresh timestamp) counts as activity, so the schedule keeps itself alive; if it ever stops, re-enable the workflow from the Actions tab.
