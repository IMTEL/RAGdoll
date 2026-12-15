# Review fixes: release notes and follow-ups (2026-10-18)

Branch `review-fixes`. It implements `docs/superpowers/plans/2026-10-18-review-fixes.md`, which addresses the findings in `docs/2026-10-18-weakness-review-fix-plan.md`.

## Deploy steps
0. **Back up MongoDB and Keycloak first** — see "Back up before every deploy" in `docs/manuals/deploy_on_server.md`. The deploy keeps the data volumes, but the access-key migration below rewrites stored keys.
0b. **Apply the realm fixes by hand** (an existing realm is never re-imported). In the Keycloak admin console, realm `ragdoll` → Clients → `ragdoll-config`:
   - Client scopes → add `basic` as a Default scope (without it tokens have no `sub` and every backend call is 401).
   - Client scopes → `ragdoll-config-dedicated` → Add mapper → By configuration → Audience: included client audience `ragdoll-config`, add to access token ON (without it the backend rejects tokens with "Audience doesn't match").
   - Realm settings → Email: configure SMTP so "Forgot password?" can send mail.
1. Set the new env vars (see `.env.example`). Real email for password reset needs `SMTP_*`; without it, reset emails go to Mailpit.
2. Deploy the backend.
3. Run `uv run python scripts/migrate_hash_access_keys.py --dry-run`, then run it without `--dry-run`. Legacy access keys keep working, and legacy keys that were "show anytime" (`view_once: false`) are encrypted so they stay revealable — this needs their plaintext, so do it before `--drop-plaintext`; the script does both in the right order. Run with `--drop-plaintext` only once you won't roll back.
4. Run `uv run python scripts/rebuild_faiss_index.py --all`. It is safe while the backend is running, and it drops stale vectors left by replaced documents. Retrieval scores are now true cosine values, so a tuned `similarity_threshold` may need lowering.
5. Deploy RAGdollConfig only together with follow-up F1 below.

## Client-facing breaking changes
1. **Speech and translation routes need credentials.** This covers `/api/chat/transcribe`, `/tts`, `/tts/warmup`, `/stt/warmup`, `/api/translate*` and `/api/transliterate*`. Send `Authorization: Bearer <user JWT>`, or an access key plus an `X-Agent-Id` header. A temporary escape hatch is `PUBLIC_SPEECH_ENDPOINTS=true`.
2. **Other routes now need credentials.**
   - `/upload/status/{task_id}` needs credentials, and returns 404 for agents the caller can't access.
   - `/api/debug/logs` needs a logged-in user and returns only that user's agents.
3. **The `ask*` routes authenticate before doing any work.** `askTranscribe` checks credentials before running Whisper.
4. **Access keys have a new format.**
   - Keys look like `rgd_<id>_<secret>` and are stored as a SHA-256 hash. Listings show `prefix`, `view_once` and `revealable`, never `key`.
   - By default (`view_once=true`) the plaintext is shown only once, in the creation response.
   - Pass `view_once=false` when creating a key (`POST /agents/{id}/accesskeys/?name=…&view_once=false`) to be able to show it again later. Such keys are also stored encrypted with `FERNET_KEY` (never in plaintext); authentication still uses the hash.
   - `GET /agents/{id}/accesskeys/{key_id}/reveal` returns `{"key": …}` for those keys. Only a logged-in owner or collaborator may call it: access-key callers get 403, unknown keys 404, and view-once keys 409. Keep old `FERNET_KEY` entries until no key needs them: a key encrypted with a key that was removed returns 409 "create a new one".
   - `/chat-accesskey` now issues a new 24 h key on every call.
5. **Provider API keys are never returned.**
   - Agent responses use `AgentPublic`, with `has_*_api_key`, `*_api_key_id` and `*_api_key_invalid`.
   - `GET /api-keys/{id}` returns masked metadata only.
   - The new `llm_api_key_id` / `embedding_api_key_id` fields reference a stored key. Only the owner can set them.
6. **New `/ask` response fields:** `citations[]`, `grounded`, and `retrieval{status, error}`. `[S#]` markers are stripped from the answer text.
7. **Speech responses add `speech_segments[]`,** one per sentence. `speech` is now a single WAV built from the per-sentence audio.
8. **Route reorder.** `GET /agents/agent-info-by-accesskey`, `/new-accesskey` and `/chat-accesskey` were previously shadowed by `/agents/{agent_id}` and are now reachable.
9. **New status codes:**
   - 413: upload larger than `MAX_UPLOAD_MB`.
   - 422: `ask*` request without a body.
   - 503: "Knowledge retrieval failed" under `on_retrieval_error="fail"`, the default.
   - 402/429: provider quota or credit problems. A provider rejecting an API key was 401 here; since 2026-12-15 it is 400 when listing models and 502 in chat, because clients read 401 as "not logged in" (`src/utils/provider_errors.py`).
   - 401: invalid or expired JWT.
   - 403: wrong access key.
10. **Uploads take an optional `kind`** (`world_lore` or `educational`).

## /ask behaviour
- **New agent setting `knowledge_scope`.** `documents_first` (the default, also for existing agents) prefers the uploaded documents and cites them, but answers from general knowledge when they don't cover the question. Such answers carry no citations and `grounded=false`. `documents_only` answers only from the documents and says so when they don't cover the question (the stricter behaviour from earlier in this release). It is set in the agent create/edit forms.

## Admin feature
Branch `admin-feature`.
- **Deploy step: create the admin role by hand.** An existing realm is never re-imported. In the Keycloak admin console, realm `ragdoll` → Realm roles → Create role `ragdoll-admin` (description "RAGdoll administrators"). Then assign it to each admin: Users → the user → Role mapping → Assign role → `ragdoll-admin`. New installs get the role from `keycloak/realm-ragdoll.json`.
- The role is read from the access token's `realm_access.roles` on every request and never stored in RAGdoll. Removing it takes effect with the user's next token.
- `GET /admin/me` tells a logged-in user whether they are an admin (`is_admin`). The other `/admin` routes return 403 without the role, and 403 for access keys.
- With `DISABLE_AUTH`, the mock user is an admin.
- **Disable and enable users** (`POST /admin/users/{id}/disable` and `/enable`). For Keycloak users the backend first sets `enabled` in Keycloak, then RAGdoll's own `User.disabled` flag. If Keycloak fails (unreachable, timeout, user not found) the answer is 502 with the reason, the RAGdoll flag is left as it was, and a failure entry is audited. Users of other providers get the RAGdoll flag only (`keycloak_updated: false`). An admin can't disable their own account (400).
- A disabled user's tokens get **403** "This account has been disabled" on every route at once, without waiting for the token to expire. Access keys of agents they own keep working until an admin transfers or disables those agents.
- `GET /admin/admins` lists the members of `ragdoll-admin` read from Keycloak. Admin membership can only be changed in Keycloak.
- **Deploy step: `KEYCLOAK_ADMIN_CLIENT_SECRET` is now required.** `docker compose` refuses to start without it; there is no default. Generate it with `openssl rand -hex 32`. The keycloak service and the backend read the same variable. New installs import the `ragdoll-admin-api` client from `keycloak/realm-ragdoll.json` with this value as its secret (the realm file no longer contains a fixed secret). On existing servers, create the client by hand or, if it was imported with the old fixed secret `ragdoll-admin-api-secret`, regenerate it, and put the secret in `.env`. See "Admin API client" in `docs/manuals/deploy_on_server.md`. Whoever holds this secret can make any account an admin, so treat it like the Keycloak admin password. Related env vars: `KEYCLOAK_ADMIN_CLIENT_ID` (with the secret empty, as when running outside compose, disabling Keycloak users and the admins list answer 503), `KEYCLOAK_ADMIN_BASE_URL` (default `KEYCLOAK_BASE_URL`), `KEYCLOAK_ADMIN_TIMEOUT_SECONDS` (default 10). Also rotate the older `ragdoll-config` client secret (`ragdoll-config-secret` in the realm file).
- **An admin who joins an agent gets normal access to its content.** Admins can make themselves a collaborator or the owner of any agent (for example to reproduce a bug). From then on they see its prompts, documents and keys like any other member, through the normal routes. The admin routes themselves never show content; such self-actions are flagged in the audit log.
- **Disable and enable agents** (`POST /admin/agents/{id}/disable` and `/enable`). While disabled, chat (`/api/chat/ask*` and the speech routes for that agent), every call made with the agent's access keys, creating access keys (including `/chat-accesskey`) and revealing keys answer **403** "This agent has been disabled by an administrator". Owners and collaborators can still edit the config, upload and delete documents, revoke keys, manage collaborators, leave and delete it. Only an admin can re-enable it. Agent responses carry `disabled_by_admin`; the normal update route ignores it.
- **Transfer, collaborators and keys.** `POST /admin/agents/{id}/owner` makes another user the owner (the previous owner becomes a collaborator unless `keep_previous_owner_as_collaborator` is false; stored provider-key references stop resolving and show the "key needs re-entry" state). `POST /admin/agents/{id}/collaborators` and `DELETE /admin/agents/{id}/collaborators/{user_id}` add and remove collaborators. `DELETE /admin/agents/{id}/access-keys/{key_id}` revokes one key, `DELETE /admin/agents/{id}/access-keys` all of them. `DELETE /admin/agents/{id}` deletes an agent (the body must repeat its name as `confirm_name`).
- **Deleting an agent now removes its data, also for owners.** `DELETE /agents/{id}` (owner) and the admin delete both remove the agent's documents, chunks, FAISS vectors and progress/upload records, and its id from every user's lists. A document that fails to delete is logged and the rest continue, so orphaned documents or chunks are possible; check the logs after a failed delete.
- **Audit log.** Every admin action writes an entry (actor, action, target, a short summary without content or secrets, time, outcome) to a new MongoDB collection, `MONGODB_AUDIT_COLLECTION` (default `audit_log`). `GET /admin/audit` lists them newest first, filterable by actor, action and target. There is no way to change or delete entries through the app.

## Follow-ups (not done)
- **F1, RAGdollConfig.** Switch stored-provider-key selection from `raw_key` to `llm_api_key_id` / `embedding_api_key_id`. Update access-key display: show plaintext on creation, use `prefix`, and offer "Show" for `revealable` keys (done on RAGdollConfig `review-fixes`). Call sites are listed in the Task 12 report.
- **Lint backlog.** 124 legacy ruff findings remain (47 are BLE001). Lint runs but doesn't gate deploy yet. Make it gate deploy once the backlog is clear.
- **Real-provider checks** (not done, because nothing in this work used the network): Gemini `text-embedding-004` availability, Gemini's handling of the new message structure, and how small models follow the JSON citation format.
- **Not in this plan:** a streaming WebSocket path with barge-in, and educational evaluations (Norwegian/English, conflicting documents).
- **Smaller items, deferred:**
  - No cross-process FAISS file lock for multiple workers.
  - `rebuild_index` can race with a live upload.
  - Embedding key errors degrade silently under `answer_without_context`.
  - `/agent-info-by-accesskey` loads every agent (rate-limit it).
  - Chinese sentences aren't split for parallel TTS.
  - The comment in `deploy.yml` still says "Tests and Lint".
