

server name: iplvr01.os.it.ntnu.no
accessed at: https://iplvr.it.ntnu.no

Service DNS: iplvr.it.ntnu.no

Traffic is allowed from NTNU’s internal network to reach your Docker containers on ports 80 (HTTP) and 443 (HTTPS).

## Where the data lives

MongoDB and Keycloak are not part of this stack. They run in the shared **iplvr-infra** repo,
which every app on the server uses:

- **MongoDB:** one server, one database and one login per app. RAGdoll's data is the `ragdoll_prod`
  database, and RAGdoll logs in as `ragdoll_app`, which can use nothing else.
- **Keycloak:** one login for every app, realm `ragdoll`, with its own PostgreSQL. The backend
  reaches it at `http://keycloak:8080`, as before. Its admin login, SMTP settings and realm file
  (`keycloak/realm-ragdoll.json`) are in iplvr-infra.

Start iplvr-infra before RAGdoll: it creates the `platform` network the backend joins. Moving a
server where either still runs in this stack: see "Moving RAGdoll's MongoDB here" and "Moving
RAGdoll's Keycloak here" in iplvr-infra's README, in that order.

All of RAGdoll's own persistent data is in named Docker volumes (see `docker-compose.yml`):

| Volume | Contents |
|---|---|
| `ragdoll_faiss_indices` | FAISS vector indexes (can be rebuilt from MongoDB with `scripts/rebuild_faiss_index.py --all`) |
| MongoDB's volume, owned by iplvr-infra | MongoDB: agents, RAGdoll user records, documents, chunks, progress |
| `platform_keycloak_db`, owned by iplvr-infra | Keycloak: user accounts, passwords, realm settings |
| `ragdoll_keycloak_data` | Keycloak's data from before the move to iplvr-infra. No longer used; delete once the move is confirmed |

`docker compose down` and `docker compose up -d --build` (what the deploy does) keep these volumes. **Never run `docker compose down -v` or `docker volume prune` on the server**: that deletes them.

Keycloak (in iplvr-infra) imports `keycloak/realm-ragdoll.json` only when the `ragdoll` realm does not exist yet. On an existing server the import is skipped, so users are never overwritten, but changes to that file must be applied by hand in the Keycloak admin console.

### Admin role

Admins need the `ragdoll-admin` realm role. On an existing server, create it once: Keycloak admin console → realm `ragdoll` → Realm roles → Create role → name `ragdoll-admin`. Assign it to each admin under Users → the user → Role mapping → Assign role. Unassigning it removes admin access from the user's next token.

### Admin API client (disabling users)

Admins disable and enable users through the Keycloak admin API, using a service-account client that can only view and manage users.

**Treat its secret like the Keycloak admin password.** `manage-users` lets the holder assign realm roles, including `ragdoll-admin`, so whoever has the `ragdoll-admin-api` client secret can make any account a RAGdoll admin. Keycloak's `/realms/` and `/admin/` paths are reachable through the public proxy, so a leaked secret is usable from outside the server.

`KEYCLOAK_ADMIN_CLIENT_SECRET` is set in two places with the same value: `iplvr-infra/.env` (Keycloak, required there by `docker compose`) and `RAGdoll/.env` (the backend). Generate it with `openssl rand -hex 32`.

**New installs:** Keycloak imports the client `ragdoll-admin-api` from iplvr-infra's `keycloak/realm-ragdoll.json` and fills in its secret from `KEYCLOAK_ADMIN_CLIENT_SECRET` at import time. Set the variable before iplvr-infra's first `docker compose up`. Changing the variable later does not change the secret in Keycloak, because the realm is imported only once; rotate it as below.

**Existing server, client not created yet:** create it once:

1. Keycloak admin console → realm `ragdoll` → Clients → Create client. Client ID `ragdoll-admin-api`, type OpenID Connect.
2. Turn on Client authentication and Service accounts roles. Turn off Standard flow and Direct access grants.
3. Service accounts roles tab → Assign role → filter by clients → assign `realm-management` `view-users`, `manage-users` and `view-realm`. Nothing else. (`view-realm` is read-only; Keycloak requires it to list who holds `ragdoll-admin`.)
4. Credentials tab → set the secret as described under "Set or rotate the secret".
5. In the server's `.env`, set:
   ```
   KEYCLOAK_ADMIN_CLIENT_ID=ragdoll-admin-api
   KEYCLOAK_ADMIN_CLIENT_SECRET=<the secret>
   ```
   Optional: `KEYCLOAK_ADMIN_BASE_URL` (default `KEYCLOAK_BASE_URL`, `http://keycloak:8080` in compose) and `KEYCLOAK_ADMIN_TIMEOUT_SECONDS` (default 10).
6. Restart the backend.

**Set or rotate the secret on an existing realm** (also do this if the realm was imported from an older `realm-ragdoll.json` that shipped the fixed secret `ragdoll-admin-api-secret`):

1. Keycloak admin console → realm `ragdoll` → Clients → `ragdoll-admin-api` → Credentials → Regenerate, and copy the new secret.
2. Put it in `.env` as `KEYCLOAK_ADMIN_CLIENT_SECRET`.
3. `docker compose up -d` so the backend picks it up. The old secret stops working as soon as it is regenerated in Keycloak.

The older `ragdoll-config` client also ships a fixed secret in `realm-ragdoll.json` (`ragdoll-config-secret`). It has no admin permissions, but rotate it the same way (Clients → `ragdoll-config` → Credentials → Regenerate, then update `KEYCLOAK_CLIENT_SECRET` in `.env` and restart the backend and RAGdollConfig).

Without `KEYCLOAK_ADMIN_CLIENT_ID` and `KEYCLOAK_ADMIN_CLIENT_SECRET` (for example when running the backend outside compose), disabling or enabling a Keycloak user and the admins list return 503 "User disabling is not configured on this server". Users of other providers can still be disabled; that only sets RAGdoll's own flag.

The admins list (`GET /admin/admins`, the "Admins" view in RAGdollConfig) shows only users who hold `ragdoll-admin` directly. Users who get the role through a group or a composite role still have admin access but are not listed.

## Back up before every deploy

```sh
# MongoDB and Keycloak (consistent online dumps), from the iplvr-infra directory
scripts/backup.sh
```

Keep the files somewhere other than the server as well.

## Restore

```sh
# From the iplvr-infra directory.
# MongoDB: replaces RAGdoll's database only
scripts/restore.sh backups/YYYY-MM-DD-HHMM-mongo.archive ragdoll_prod

# Keycloak: replaces every account, password and realm setting, for every app
scripts/restore-keycloak.sh backups/YYYY-MM-DD-HHMM-keycloak.dump
```
