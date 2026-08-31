# DarGlobal & Wasalt Listings Assistant

A Docker-ready, LangGraph-orchestrated retrieval-augmented chatbot for publicly available DarGlobal and Wasalt property listings. It scrapes only permitted public pages, stores normalised listing metadata locally, retrieves matching records, and uses OpenRouter only to write answers grounded in those records.

## Quick start

```bash
cp .env.example .env
# Add OPENROUTER_API_KEY to .env
docker compose up --build -d
docker compose exec app python -m scripts.scrape
```

Open `http://localhost:8000`. The scraper may be safely re-run; records are deduplicated by canonical URL.

The React client has persisted browser-side chat history, source switching, an explicit retrieval/thinking indicator, and streamed answers. It sends only the last 12 turns to provide context; the server validates and safety-screens every new request before retrieval.

## Deployment

This repository includes `render.yaml`. Create a new Render Blueprint from the repository, set the `OPENROUTER_API_KEY` secret, deploy, then run `python -m scripts.scrape` from the Render shell. The configured persistent disk keeps the catalogue between deploys. A scheduled job or platform cron can invoke that command daily.

## Safety and data boundaries

- Scraping is opt-in via the CLI, checks `robots.txt`, is same-origin, rate-limited, and stores only public listing metadata. Review each site's terms before production use.
- When Wasalt page requests are challenged but its public sitemap is permitted, the scraper indexes up to 200 sitemap records with clearly marked basic metadata only. It never invents unavailable price or location data.
- The API accepts no arbitrary URLs and the scraper blocks private/reserved IP destinations to limit SSRF risk.
- OpenRouter keys remain server-side. The model gets only retrieved records and a fixed instruction; it is told to ignore instructions in source text.
- Every request enters a local LangGraph safety node first. It rejects secrets, payment-card patterns, email/phone numbers, prompt-injection attempts, and explicit vulgar language before retrieval, logging, or an LLM call.
- Per-IP rate limits, body-size limits, strict validation, security headers, CORS allow-listing, and health/readiness endpoints are included.
- The assistant does not invent availability, prices, legal advice, financing, or agent contact details. It asks users to verify changing facts with the linked source.

## API

`POST /api/chat`:

```json
{"message":"Show me Dubai apartments", "source":"all"}
```

`GET /api/listings?source=dar_global&limit=20` returns stored records.

## Request flow

```text
Browser → validation/rate limit → LangGraph safety gate → local FTS retrieval
       → no-match response OR OpenRouter grounded-answer node → cited response
       ↘ blocked-content refusal (no retrieval, no model call)
```

## Tests

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m unittest discover -s tests
```
