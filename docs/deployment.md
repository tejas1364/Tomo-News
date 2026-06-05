# Deployment & scheduling

## Vercel setup

1. Create a Vercel account and a token at
   <https://vercel.com/account/tokens>. Put it in `.env` as `VERCEL_TOKEN`.
2. (Optional, for team accounts) find your team id (`team_…`) and set
   `vercel.team_id` in `config.json`.
3. Set `vercel.project` to the name you want. On the first deploy the project is
   created automatically and served at `https://<project>.vercel.app`.

Deployment uses Vercel's REST API directly — **no Node, npm, or Vercel CLI
required.** The script uploads a single `index.html` and targets production.

```bash
python3 tomo_news.py            # build + deploy
python3 tomo_news.py --dry-run  # build to site/index.html only
```

If `VERCEL_TOKEN` is missing the script still builds the page and just skips the
deploy, so `--dry-run` (or no token) is a safe way to preview.

## Scheduling

The script runs once and exits, so any scheduler works.

### GitHub Actions (recommended — no machine to keep on)

A ready workflow is in [`.github/workflows/daily.yml`](../.github/workflows/daily.yml).
Add your secrets under **Settings → Secrets and variables → Actions**:

- `ANTHROPIC_API_KEY`
- `VERCEL_TOKEN`
- `NOTIFY_WEBHOOK` (optional)

The workflow runs on a daily cron and can also be triggered manually. Note that
GitHub Actions cron times are in UTC, and weather is resolved client-side in the
reader's browser regardless of where the build ran.

### cron (a Linux box / always-on Mac)

```cron
# 7:00 AM daily
0 7 * * *  cd /path/to/tomo-news && /usr/bin/python3 tomo_news.py >> run.log 2>&1
```

### launchd (macOS)

Create `~/Library/LaunchAgents/com.tomonews.daily.plist` with a
`StartCalendarInterval` entry that runs `python3 /path/to/tomo-news/tomo_news.py`,
then `launchctl load` it. (cron is simpler if you don't need launchd specifics.)

## Live demo on GitHub Pages

A second workflow, [`.github/workflows/pages.yml`](../.github/workflows/pages.yml),
publishes the rendered sample to GitHub Pages as a public demo. It serves a
static page and needs **no secrets** — the weather resolves in each visitor's
own browser, so the demo discloses nothing about you.

Enable it once: **Settings → Pages → Build and deployment → Source: GitHub
Actions.** Then every push to `main` (or a manual run) deploys, and the demo
appears at `https://<user>.github.io/<repo>/`.

This is a static showcase of the sample. To make the demo update with real news
daily, run the full pipeline in CI (with `ANTHROPIC_API_KEY`) and copy its
`site/index.html` into the Pages artifact instead of the sample — but note that
costs an LLM call per run and is usually unnecessary for a demo.

## Notifications

Set `notify.webhook_url` in `config.json` or `NOTIFY_WEBHOOK` in `.env` to have
the script POST `{ "text": "Today's brief is ready: … <url>" }` after a
successful deploy. This works with Slack/Discord incoming webhooks and most
custom endpoints. Leave it empty to disable.
