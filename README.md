# n8n Workflows: Free Tier

Production-minded n8n workflows exported as code. Every workflow runs on a self-hosted
**n8n 2.x** with **external Python/JS task runners** in Docker. Each one has credentials
referenced by placeholder name, settings in one `Config` node, no saved test data, and a
validator that runs before anything is committed.

> **Want the full production bundle?** AI alert triage, PR review + release notes, RAG
> knowledge-base sync, lead enrichment with human approval gates and more.
> **[Get the DevTools Hub kits →](https://devtools-hub-2se.pages.dev/kits/)**

## Contents

| Path | What it does |
| --- | --- |
| [`workflows/global-error-handler.json`](workflows/global-error-handler.json) | Error Trigger → structured, deduplicated Slack alert (workflow, failed node, error, execution link). |
| [`workflows/quote-triage.json`](workflows/quote-triage.json) | Authenticated webhook → customer lookup → Python scoring → Slack alert (expedited) or queue API (standard) → JSON status response. |
| [`workflows/ai-pr-summarizer-lite.json`](workflows/ai-pr-summarizer-lite.json) | Signed GitHub PR webhook → AI Agent + Structured Output Parser (summary, risk, files) → PR comment. |
| [`workflows/webhook-postgres-ingestor.json`](workflows/webhook-postgres-ingestor.json) | Header-authenticated webhook → payload validation → idempotent Postgres upsert (`ON CONFLICT DO UPDATE`) → JSON response (`200` / `400` / `500`). |
| [`workflows/rss-changelog-digest.json`](workflows/rss-changelog-digest.json) | Weekday schedule → RSS feeds → Postgres seen-item dedup → AI Agent + Structured Output Parser → Slack digest. |
| [`scripts/validate_workflows.py`](scripts/validate_workflows.py) | Hygiene and secret checks for every workflow JSON file. |
| [`docker-compose.yml`](docker-compose.yml) | n8n + external task runners, both pinned to `2.47.7`. |
| [`.env.example`](.env.example) | Every environment variable the stack reads. |

## Self-hosted n8n with Python task runners

The Compose stack runs n8n with **external task runners** (`N8N_RUNNERS_MODE=external`). Code
nodes run in a separate `n8nio/runners` container, which gives you native Python
(`pythonNative`) and isolated JavaScript instead of running user code inside the n8n
process. Both images are pinned to the same version: the runner and broker must match, so
bump both tags together.

```powershell
Copy-Item .env.example .env   # then set a strong N8N_RUNNERS_AUTH_TOKEN (openssl rand -hex 32)
docker volume create n8n_data
docker compose up -d
```

Open http://localhost:5678.

| Variable | Required | Purpose |
| --- | --- | --- |
| `N8N_RUNNERS_AUTH_TOKEN` | yes | Shared secret between n8n's task broker and the runners. |
| `GENERIC_TIMEZONE` | no (`Europe/Lisbon`) | Timezone for schedules and timestamps. |
| `N8N_EDITOR_BASE_URL` | no (`http://localhost:5678`) | Used to build execution links in error alerts. |
| `N8N_WEBHOOK_URL` | no (`http://localhost:5678/`) | Public webhook base URL. Set it to your tunnel or domain so GitHub and Slack can reach you. |

The runner container mounts [`n8n-task-runners.json`](n8n-task-runners.json) as its launcher
config. Its JavaScript runner sets `NODE_FUNCTION_ALLOW_BUILTIN=crypto` in `env-overrides`, so
Code nodes can verify webhook signatures.

**Deploying beyond localhost?** See the
[DevTools Hub self-hosting and deployment guides](https://devtools-hub-2se.pages.dev/guides/self-hosting-n8n-on-railway)
(Railway walkthrough). Still choosing a platform? Read
[n8n vs Make vs Zapier](https://devtools-hub-2se.pages.dev/guides/n8n-vs-make-vs-zapier-for-ai-agents/).

## Importing the workflows

1. Import the files from **Workflows → Import from File**, or use the CLI:

   ```powershell
   docker compose cp workflows n8n:/tmp/workflows
   docker compose exec n8n n8n import:workflow --separate --input=/tmp/workflows
   ```

2. Create the credentials the workflows reference by name (**Credentials → Add**). Then open each
   node with a warning and select the credential.

   | Credential name | Type | Used by |
   | --- | --- | --- |
   | `Slack Alert Account` | Slack API (bot token, `chat:write`) | Global Error Handler, Quote Triage |
   | `Quote Triage Webhook Auth` | Header Auth (e.g. name `X-API-Key`, long random value) | Quote Triage |
   | `GitHub PR Bot` | GitHub API (token with *Pull requests: read* and *Issues: write*) | AI PR Summarizer |
   | `Anthropic Account` | Anthropic API | AI PR Summarizer |
   | `Ingest Webhook Auth` | Header Auth | Webhook to Postgres Ingestor |
   | `Postgres Account` | Postgres | Webhook to Postgres Ingestor, RSS Changelog Digest |
   | `Anthropic Account` | Anthropic API | also used by RSS Changelog Digest |
   | `Redis Account` | Redis (optional) | Global Error Handler, only with `dedupBackend = redis` |

3. Edit each workflow's **`Config`** node (or the constants at the top of **Verify Signature**
   for the PR summarizer).
4. Activate **Global Error Handler** first. Then, in each other workflow, open
   **Settings → Error workflow** and pick *Global Error Handler*. The exports deliberately
   carry no `errorWorkflow` ID, because IDs differ on every instance.
5. Activate the workflows. They are exported with `"active": false`.

On Windows, call `curl.exe` (not the PowerShell `curl` alias) for the examples below.

---

### Global Error Handler

`Error Trigger → Config → Build Alert → Redis Dedup?`
`→ Redis INCR → First in Window? | Drop Repeat Alerts → Send Slack Alert`

- Extracts the workflow name and ID, the failed node, the error message, the execution ID and
  the execution URL. It also handles errors thrown by a trigger itself, which have no execution.
- **Dedup:** repeated failures with the same workflow, node and normalised message (digits
  and whitespace ignored) inside `dedupWindowMinutes` are suppressed. Pick a backend with
  `dedupBackend`:

  | `dedupBackend` | How it works | Trade-off |
  | --- | --- | --- |
  | `n8n` (default) | **Remove Duplicates** node with a time-bucketed key. | No extra infrastructure. n8n records a key only when the run ends, so failures arriving at the same instant can each alert. A repeat that crosses a window boundary alerts again. |
  | `redis` | Atomic `INCR` with a TTL of `dedupWindowMinutes`. | Simultaneous failures collapse into one alert. Each repeat refreshes the TTL, so a long failure storm produces one alert. Needs a Redis instance. |

  If the dedup step itself fails, the alert is sent rather than dropped. If Redis is
  unreachable, n8n waits for it to reconnect, so alerts are delayed, not lost.
- Sends Slack Block Kit (header, fields, error block) with a plain-text fallback and 3 retries.

**Switching to Redis:** create a `Redis Account` credential, open **Redis INCR**, select it, and
enable the node (it ships disabled, so you can publish without a Redis credential). Then set
`dedupBackend` to `redis`. If you set `redis` but leave the node disabled, the workflow falls
back to `n8n` dedup.

| `Config` field | Default | Meaning |
| --- | --- | --- |
| `slackChannel` | `#n8n-alerts` | Channel to post to (invite the bot first). |
| `dedupWindowMinutes` | `30` | `0` disables dedup. |
| `dedupBackend` | `n8n` | `n8n` or `redis` (see above). |
| `redisKeyPrefix` | `n8n:error-alert:` | Prefix for Redis keys when `dedupBackend = redis`. |

**Test it:** Error Trigger workflows only fire for *production* executions. To test, create a
small workflow with a Webhook trigger followed by a **Stop and Error** node and set its error
workflow to *Global Error Handler*. Activate it, then call its production URL twice:

```bash
curl -X POST http://localhost:5678/webhook/<your-test-path>
```

The first call posts an alert. The second call is suppressed.

---

### Webhook to Postgres Idempotent Ingestor

`Webhook (Header Auth) → Config → Validate Payload → Valid? → Upsert Event (Postgres) → Respond 200 | Respond 500`
`Valid? (no) → Respond 400`

- Create the `ingested_events` table first (the DDL is in the workflow's **Setup Notes** sticky).
- `POST /webhook/ingest-event` with `{"event_id","event_type","occurred_at","data":{…},"source"}`.
  `event_id` is the idempotency key: a retry updates the same row instead of adding a new one.
- An event with an older `occurred_at` than the stored row is ignored (`ignored_stale`).
- Responses: `200` (`created`, `updated` or `ignored_stale`), `400` with an `errors` list, `500` if
  Postgres is unreachable (the sender should retry).

| `Config` field | Default |
| --- | --- |
| `allowedEventTypes` | `order.created,order.updated,user.signed_up` (empty = allow any) |
| `maxPayloadBytes` | `65536` |

---

### Scheduled RSS and Changelog Digest

`Schedule → Config → Split Feeds → Read Feed → Collect Candidates → Find Unseen (Postgres) → Build Prompt`
`→ Has New Items? → AI Agent (Claude + Structured Output Parser) → Build Digest → Post Digest → Mark Seen (Postgres)`

- Create the `rss_seen_items` table first (DDL in **Setup Notes**).
- Runs weekdays at 08:00. Items already in `rss_seen_items` are skipped, and new ones are recorded
  **only after Slack accepts the digest**, so a failed run is retried next time.
- Titles and links in the digest come from the feeds, never from the model. If the model call fails,
  the digest falls back to plain headlines. One dead feed is reported in the digest footer. If
  every feed fails, the run fails so your error workflow fires.

| `Config` field | Default |
| --- | --- |
| `feedUrls` | comma-separated RSS/Atom URLs |
| `slackChannel` | `#changelog-digest` |
| `lookbackDays` / `maxCandidates` / `maxItems` | `7` / `60` / `15` |

---

### Quote Triage

`Webhook (Header Auth) → Config → Customer Lookup ⟶ Merge → Score Quote (Python) → Is Expedited?`
`→ Alert Sales (Slack) | Log to Standard Queue (HTTP) → Respond to Webhook`

- **Auth:** requests without the header configured in `Quote Triage Webhook Auth` get a `403`.
- **Lookup:** `GET {customerLookupUrl}/{customer_id}`. If the lookup fails, the quote is still
  scored and the response reports `customer_lookup_ok: false`. If your CRM needs auth, add a
  credential to the **Customer Lookup** node.
- **Scoring (Python):** `qty` safely defaults to `0` when it is missing, non-numeric or
  negative. A quote is *expedited* when `qty ≥ expeditedQtyThreshold` or the notes contain an
  urgent keyword. `requires_cad` is set when the notes mention CAD.
- **Routing:** expedited quotes post to Slack. Standard quotes are POSTed as JSON to
  `queueLogUrl`. Swap that node for Google Sheets, Airtable or your ticketing API as needed.

| `Config` field | Default |
| --- | --- |
| `customerLookupUrl` | `https://crm.example.com/api/customers` |
| `queueLogUrl` | `https://queue.example.com/api/quotes` |
| `slackChannel` | `#sales-expedited` |
| `expeditedQtyThreshold` | `50` |
| `urgentKeywords` | `urgent,asap,rush,expedite` |

```bash
curl -X POST http://localhost:5678/webhook/quote-triage \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <value from Quote Triage Webhook Auth>" \
  -d '{"customer_id":"CUST-1001","sku":"SKU-LINEAR-GUIDE-20","qty":50,"notes":"Need CAD drawings, urgent delivery"}'
```

Response:

```json
{
  "status": "accepted",
  "priority": "expedited",
  "reasons": ["qty >= 50", "keywords: urgent"],
  "requires_cad": true,
  "customer_lookup_ok": true,
  "missing_fields": []
}
```

`status` is `needs_review` when `customer_id` or `sku` is missing, and `routing_failed` if the
Slack or queue call failed after retries.

---

### AI PR Summarizer (Lite)

`GitHub PR Webhook → Verify Signature → Respond to GitHub → Should Summarise? → Fetch PR Files`
`→ Build Review Context → AI Agent (Claude + Structured Output Parser) → Build Comment → Post PR Comment`

- **Security:** checks GitHub's `X-Hub-Signature-256` HMAC over the raw request body with a
  constant-time compare. Unsigned or badly signed requests get a `401` and never reach the model.
  PR text is treated as untrusted input in the system prompt.
- **Scope:** handles `pull_request` events with action `opened`, `reopened` or
  `ready_for_review`. It skips drafts and replies `200` to GitHub's `ping`.
- **Output:** the Structured Output Parser enforces `summary`, `risk_level`
  (`low`/`medium`/`high`), `risk_reasons` and `files_touched[]`. The workflow posts these as a
  PR comment.
- Diffs are truncated (50 files, 1,500 characters per file, 30,000 in total) to bound token cost.
  The chat model is `claude-sonnet-5-5`. Change it in **Claude Chat Model**, or swap in any other
  chat-model node.

**Setup:**

1. Set `WEBHOOK_SECRET` at the top of the **Verify Signature** Code node.
2. In GitHub, open **Repo → Settings → Webhooks → Add webhook**:
   - Payload URL: `{N8N_WEBHOOK_URL}webhook/github-pr-summary`
   - Content type: `application/json`
   - Secret: the same value as `WEBHOOK_SECRET`
   - Events: *Pull requests*

**Test with a signed request** (use a real open PR so the GitHub API calls succeed):

```bash
SECRET='your-webhook-secret'
BODY='{"action":"opened","repository":{"name":"my-repo","owner":{"login":"my-org"}},"pull_request":{"number":42,"title":"Add retry to payment client","body":"Adds exponential backoff.","draft":false,"user":{"login":"dev"},"base":{"ref":"main"},"head":{"ref":"feat/retry"},"additions":120,"deletions":8,"changed_files":3}}'
SIG=$(printf '%s' "$BODY" | openssl dgst -sha256 -hmac "$SECRET" | sed 's/^.* //')

curl -X POST http://localhost:5678/webhook/github-pr-summary \
  -H "Content-Type: application/json" \
  -H "X-GitHub-Event: pull_request" \
  -H "X-Hub-Signature-256: sha256=$SIG" \
  --data-binary "$BODY"
```

The lite version posts a new comment for each handled event. The paid
[PR review and release-notes kit](https://devtools-hub-2se.pages.dev/kits/) updates a single
comment in place, reviews on every push, adds inline suggestions and drafts release notes.

---

## Contributing and exporting changes

Export from n8n, strip instance data, then validate:

```powershell
docker compose exec n8n n8n export:workflow --all --separate --pretty --output=/tmp/export
docker compose cp n8n:/tmp/export/. workflows/
python scripts/validate_workflows.py
```

Raw exports carry `id`, `versionId`, `meta.instanceId`, `"active": true`, saved test data
and credential IDs. The validator fails until these are removed, and it also checks for
hard-coded secrets and orphaned nodes. Exit code `1` means at least one file failed.

## Related Tools & Guides

- [n8n Self-Hosted vs. Cloud Cost Calculator](https://devtools-hub-2se.pages.dev/calculators/n8n-self-hosted-vs-cloud) — Compares n8n Cloud plans with self-hosting on Railway, Hetzner or DigitalOcean and shows the break-even execution volume.
- [DevTools Hub guides](https://devtools-hub-2se.pages.dev/guides) — Integration guides and comparisons, including self-hosting n8n on Railway and n8n vs Make, Zapier and Temporal.

## Production Kits

- [DevOps, Docker & CI/CD Engineering Pack](https://devtools-hub-2se.pages.dev/kits/devops-cicd-prompt-pack) — 100 prompt workflows for Dockerfiles, GitHub Actions, Terraform, and OpenTelemetry.
- [n8n Production Workflow Bundle](https://devtools-hub-2se.pages.dev/kits) — 16 hardened n8n 2.47.7 workflows across AI Agents/MCP/RAG and DevOps/Incident Ops, plus a Docker Compose stack.
- [All-Access Complete Bundle](https://devtools-hub-2se.pages.dev/kits/complete-bundle) — All 3 prompt packs (330 workflows) and all 16 n8n workflows in one package.

## License

Released under the [MIT License](./LICENSE).
