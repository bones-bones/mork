# hellscube-bridge (Devvit)

Devvit app that posts image submissions to a subreddit on behalf of an external backend (Discord bot, webhook, cron job, etc.).

## External endpoint (GCP → Reddit)

Production callers outside Reddit use [external endpoints](https://developers.reddit.com/docs/capabilities/server/external-endpoints):

|                  |                                                                                               |
| ---------------- | --------------------------------------------------------------------------------------------- |
| **Manifest key** | `server.externalEndpoints.postCard` in `devvit.json`                                          |
| **Route**        | `POST /external/post-card`                                                                    |
| **Scopes**       | `global` (managed App Token)                                                                  |
| **Public URL**   | `https://hellscube-bridge-{subreddit-id}-external.devvit.net/external/post-card`              |
| **Auth header**  | `Authorization: Bearer devvit_at_…`                                                           |
| **Mod docs**     | [`docs/hellscube-bridge/external-endpoint.md`](../docs/hellscube-bridge/external-endpoint.md) |

Use the subreddit **t5 id without the `t5_` prefix** (e.g. `t5_21otlg` → `21otlg`).

**Request body:**

```json
{
  "title": "Card Name by Author was accepted into SET",
  "imageUrl": "https://storage.googleapis.com/.../card.png",
  "flairId": "optional-flair-uuid",
  "subredditName": "HellsCube"
}
```

**Success response:**

```json
{
  "ok": true,
  "postId": "t3_…",
  "permalink": "/r/HellsCube/comments/…"
}
```

## In-app route (optional)

`POST /api/post-card` — for Devvit webview clients only. Auth via global setting `postCardSecret` (CLI). **Not** reachable from GCP.

## Card of the day (scheduler)

Daily HC6 post at **10:00 UTC** via Devvit Scheduler when enabled. Uses a bundled HC6 unique-prints JSON (`src/server/data/hc6-unique-prints.json`) so Devvit does not need to fetch Hellfall or GCS for the card list.

**Flag (pair with Discord):**

| Path                       | `REDDIT_COTD_VIA_DEVVIT` (VM) | `cardOfTheDayViaDevvit` (app setting) |
| -------------------------- | ----------------------------- | ------------------------------------- |
| Devvit                     | `1`                           | `true`                                |
| Legacy Lifecycle/asyncpraw | off                           | `false`                               |

|             |                                       |
| ----------- | ------------------------------------- |
| **Cron**    | `0 10 * * *`                          |
| **Handler** | `/internal/scheduler/card-of-the-day` |
| **Dedup**   | Redis `cotd:lastDate`                 |

Details: [`docs/hellscube-bridge/scheduler.md`](../docs/hellscube-bridge/scheduler.md).

## Reddit → Discord mirror (PostSubmit)

When enabled, mirrors inbound submission flairs to `#reddit` via Discord webhook.

|             |                                                      |
| ----------- | ---------------------------------------------------- |
| **Trigger** | `onPostSubmit` → `/internal/triggers/on-post-submit` |
| **Dedup**   | Redis `mirror:posted:{postId}`                       |
| **HTTP**    | `discord.com` (webhook)                              |

Details: [`docs/hellscube-bridge/mirror.md`](../docs/hellscube-bridge/mirror.md).

## Discord → Reddit reply

|                  |                                                         |
| ---------------- | ------------------------------------------------------- |
| **Manifest key** | `server.externalEndpoints.replyToPost` in `devvit.json` |
| **Route**        | `POST /external/reply-to-post`                          |
| **Auth**         | Managed App Token (`Authorization: Bearer devvit_at_…`) |
| **Body**         | `{ "postId": "abc123", "text": "…" }`                   |

Details: [`reply.md`](reply.md).

## Deferred redditcatchup queue

Large compile-veto batches enqueue Hellfall GCS URLs into Devvit Redis; Discord `!redditcatchup` / hourly catchup / mod menu drain them.

|                  |                                                              |
| ---------------- | ------------------------------------------------------------ |
| **Manifest keys** | `deferredEnqueue`, `deferredDrain`, `deferredStatus`        |
| **Routes**       | `/external/deferred-enqueue`, `-drain`, `-status`            |
| **Redis**        | `deferred:queue` (zset) + `deferred:items` (hash)            |
| **Mod menu**     | “Post 1 deferred Reddit card” → `/internal/menu/drain-deferred` |
| **VM flag**      | `REDDIT_DEFERRED_VIA_DEVVIT=1` — Mork catchup uses `/external/post-card`; Redis enqueue/drain unused by Mork |

Details: [`docs/hellscube-bridge/deferred.md`](../docs/hellscube-bridge/deferred.md).

## Daily submissions gallery

Mork POSTs picked `#submissions` picture URLs to Devvit. **Native multi-image gallery posts are blocked** until Reddit exposes a gallery API; Mork then falls back to asyncpraw.

|                  |                                                         |
| ---------------- | ------------------------------------------------------- |
| **Manifest key** | `server.externalEndpoints.postGallery` in `devvit.json` |
| **Route**        | `POST /external/post-gallery`                           |
| **Auth**         | Managed App Token (`Authorization: Bearer devvit_at_…`) |
| **Body**         | `{ "title"?: "…", "imageUrls": ["https://…"] }`         |

Details: [`docs/hellscube-bridge/gallery.md`](../docs/hellscube-bridge/gallery.md).

## Readiness checklist

Config is in place for when Reddit enables external endpoints on your account:

- [x] `devvit.json` declares `server.externalEndpoints.postCard` → `/external/post-card` with `scopes: ["global"]`
- [x] Server handler at `src/server/routes/api.ts` (`external.post('/post-card', …)`)
- [x] `permissions.reddit` (moderator) + `permissions.http` (`api.skeleton.club`, `storage.googleapis.com`, `discord.com`)
- [x] Card-of-the-day scheduler (`card-of-the-day` cron + Hellfall search)
- [x] Reddit → Discord mirror (`onPostSubmit` + webhook; default off)
- [x] Discord → Reddit replies (`/external/reply-to-post`; default off on VM)
- [x] Daily gallery `/external/post-gallery` (native multi-image blocked; default off on VM)
- [x] Deferred catchup via `/external/post-card` (Mork owns `deferred_reddit/`; Redis endpoints unused by Mork)
- [x] Mork client (`reddit_devvit.py`) validates external URL + managed token format
- [x] Mod-facing endpoint documentation
- [ ] Reddit [external endpoints access](https://developers.reddit.com/docs/capabilities/server/external-endpoints) approved for your account
- [ ] `npx devvit publish` (needs privacy + terms URLs — see [Legal pages](#legal-pages))
- [ ] Managed App Token created in [developer settings](https://developers.reddit.com/apps/hellscube-bridge/developer-settings)
- [ ] Installed on r/HellsCube (`npx devvit install r/HellsCube`)
- [ ] VM `.env` set; `REDDIT_ACCEPT_VIA_DEVVIT=1`

### After approval

1. Upload/publish latest version: `npx devvit publish --bump=patch`
2. Developer settings → create **App Token** → copy `devvit_at_…` once
3. On the VM:

```bash
REDDIT_ACCEPT_VIA_DEVVIT=1
DEVVIT_POST_CARD_URL=https://hellscube-bridge-21otlg-external.devvit.net/external/post-card
DEVVIT_POST_CARD_SECRET=devvit_at_…
```

4. Smoke test from VM:

```bash
curl -sS -X POST "$DEVVIT_POST_CARD_URL" \
  -H "Authorization: Bearer $DEVVIT_POST_CARD_SECRET" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json" \
  -d '{"title":"Test","imageUrl":"https://storage.googleapis.com/…/card.png","subredditName":"HellsCube"}'
```

Until approval, keep `REDDIT_ACCEPT_VIA_DEVVIT` off — asyncpraw fallback handles production.

## Local development

Requires Node **≥ 22.20**.

```bash
npm install
npx devvit login
npm run dev          # playtest on a test subreddit
```

## Deploy

```bash
npm run deploy       # private upload (playtest)
npm run launch       # publish (unlisted; needs legal URLs)
```

## Legal pages

Required for publish (HTTP fetch). Host from repo `docs/` via GitHub Pages:

- [`docs/hellscube-bridge/privacy.html`](../docs/hellscube-bridge/privacy.html)
- [`docs/hellscube-bridge/terms.html`](../docs/hellscube-bridge/terms.html)

URLs: `https://bones-bones.github.io/mork/hellscube-bridge/privacy.html` (and `terms.html`).

## CI

- `.github/workflows/devvit-ci.yml` — typecheck + build
- `.github/workflows/devvit-deploy.yml` — manual upload (`DEVVIT_TOKEN`)
