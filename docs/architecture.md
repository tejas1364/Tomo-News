# Architecture

Tomo News is a single-pass pipeline in one file (`tomo_news.py`). It is
deliberately small, dependency-free, and easy to read end to end.

## Pipeline

1. **Gather (Python).**
   - `gather_news()` fetches each section's feeds, parses RSS *and* Atom,
     strips tracking params from links, drops non-`http(s)` links, deduplicates
     by normalized title, and tags each candidate with an ID (`T1`, `B2`, …).
   - `gather_markets()` reads daily CSV quotes from Stooq and computes the
     day-over-day change. Per-symbol best-effort.
   - `gather_wordle()` reads the official NYT solution for today; falls back to
     a rotating local word.
   - `pick_quote()` selects a quote by day-of-year.

2. **Select (LLM).** `select_stories()` builds one prompt from your section
   config (labels, topics, counts) plus the gathered candidates, and asks the
   model to return a strict JSON object: a date, a one-line top story, a
   takeaway, and the chosen stories per section (each with the candidate's ID,
   a headline, source, and a one-line "why it matters"). The model is told to
   use only the provided text and is given **no tools**.

3. **Render (Python).** `render_html()` maps each chosen story's ID back to its
   real URL, HTML-escapes everything, and fills a fixed newspaper template. The
   page includes two pieces of self-contained client-side JavaScript:
   - location-aware weather (browser geolocation → NWS, with a fallback city);
   - the Daily Word game (the answer is base64-embedded, not plaintext).

4. **Deploy (Python).** `deploy_to_vercel()` POSTs the single `index.html` to
   Vercel's REST API targeting production. `notify()` optionally pings a
   webhook.

## Why an LLM only transforms text

The model never browses or runs anything. It receives already-gathered, real
headlines and returns a selection as JSON. This keeps it fast and cheap, makes
the output deterministic in shape, and means a malicious headline can at worst
produce odd copy — never code execution or data access. As defense in depth the
`claude_cli` provider runs with all tools disabled in a throwaway directory.

## Trust boundaries

| Input | Trust | Handling |
|-------|-------|----------|
| RSS/Atom feeds | untrusted | HTML-escaped on render; links scheme-checked + `rel=noopener`; titles only used as text. |
| NYT Wordle answer | semi-trusted | validated as 5 alpha chars; base64-embedded. |
| Stooq CSV | semi-trusted | parsed as floats; failures drop the symbol. |
| LLM output | untrusted | parsed as JSON; story IDs map to server-known URLs (the model never supplies URLs); all fields escaped. |
| Secrets | — | read from `.env` into the environment; never written to tracked files. |

## Extending

- **New section:** add an entry to `config.json` `sections` with a unique `key`
  and `prefix`, a `topic` line, and feeds. No code change.
- **Different LLM:** set `llm.provider`. Adding another provider is a small
  function alongside `_llm_anthropic_api()` / `_llm_claude_cli()`.
- **Different host:** `deploy_to_vercel()` is the only host-specific piece;
  swap it for any static host's API or write the file and deploy out-of-band.
