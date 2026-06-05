# Configuration

All behavior is controlled by `config.json` (copy it from
`config.example.json`). Secrets are kept separately in `.env`.

## Top-level fields

| Field | Type | Description |
|-------|------|-------------|
| `masthead` | string | The paper's name, shown large at the top. |
| `motto` | string | Italic tagline under the masthead. Optional. |
| `output_dir` | string | Where `index.html` is written. Default `site`. |
| `weather.fallback` | object | `{ "lat", "lon", "name" }` used when the reader denies location or is outside U.S. coverage. |
| `markets` | array | `[symbol, label]` pairs. [Stooq](https://stooq.com) symbols (e.g. `^spx`, `^ndq`, `^dji`, `btcusd`). Empty array hides the ticker. |
| `wordle` | bool | Whether to include the Daily Word game. |
| `quotes` | array | `[quote, author]` pairs; one is chosen per day by date. |
| `llm` | object | LLM provider settings (below). |
| `vercel` | object | Deploy target (below). |
| `notify.webhook_url` | string | Optional webhook to POST `{ "text": ... }` when published. Can also be set via `NOTIFY_WEBHOOK` in `.env`. |
| `sections` | array | The heart of the config — your sections and their feeds (below). |

## Sections

Each entry in `sections` defines one section of the brief **and** the feeds its
candidate stories are gathered from:

```json
{
  "key": "TECH",
  "label": "Tech",
  "prefix": "T",
  "count": 3,
  "topic": "a technology, product, gadget, software, AI, or consumer tech itself",
  "feeds": [
    ["The Verge", "https://www.theverge.com/rss/index.xml"],
    ["BBC", "https://feeds.bbci.co.uk/news/technology/rss.xml"]
  ]
}
```

| Field | Description |
|-------|-------------|
| `key` | Stable identifier used in the LLM's JSON output. Uppercase, unique. |
| `label` | Display name of the section heading. |
| `prefix` | One letter used to tag candidate IDs (e.g. `T1`). Unique per section. |
| `count` | How many stories to include in this section. |
| `topic` | A short description of what belongs here. The model routes stories **by topic**, not by which feed they came from, so this guides classification and de-overlap between sections. |
| `feeds` | List of `[source_label, feed_url]`. RSS or Atom both work. For `Google News` feeds the source name is parsed from each headline automatically. |

Sections render in the order listed. Order is also reading order on the page.

### Finding feeds

Most outlets publish RSS. A flexible option is Google News, which lets you build
topic or search feeds:

- Topic: `https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=en-US&gl=US&ceid=US:en`
- Search: `https://news.google.com/rss/search?q=YOUR+QUERY+when:1d&hl=en-US&gl=US&ceid=US:en`

### Local news

The example includes a `LOCAL` section pinned to Washington, DC. To make it your
own, swap its feeds for your city: a local outlet's RSS plus a Google News search
for your area, e.g. `q=Austin+TX+when:1d`. Because the published page is static
and built once for everyone, the Local section is local to **you (the
publisher)**, not to each reader. Truly per-reader local news isn't possible in a
static page (the LLM curates at build time, and browsers can't read most news
feeds cross-origin) — the closest reader-aware option is a client-side link to
live local coverage for the visitor's detected city.

## LLM

```json
"llm": {
  "provider": "anthropic_api",
  "model": "claude-sonnet-4-5",
  "max_tokens": 2000,
  "claude_bin": "claude"
}
```

- `provider`: `anthropic_api` (default) uses the Anthropic Messages API and
  requires `ANTHROPIC_API_KEY` in `.env`. `claude_cli` shells out to a local
  [Claude Code](https://docs.claude.com/en/docs/claude-code) binary instead
  (`claude_bin`), with all tools disabled.
- `model`: any current Anthropic model id. A Sonnet-class model is plenty for
  this selection/summarization task and keeps cost low. Update as new models
  ship.
- `max_tokens`: response budget. 2000 comfortably fits a multi-section brief.

## Vercel

```json
"vercel": { "project": "daily-brief", "team_id": "", "url": "" }
```

- `project`: the Vercel project name; also becomes the production subdomain
  (`<project>.vercel.app`). Use a hard-to-guess name if you want the page to be
  effectively unlisted.
- `team_id`: your Vercel team id (`team_…`) if the project lives under a team;
  leave empty for a personal account.
- `url`: the stable production URL to report after deploys. If empty, the
  script uses the URL the API returns. Setting it explicitly keeps the
  reported/notified link stable across deploys.
