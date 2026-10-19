

server name: iplvr01.os.it.ntnu.no
accessed at: https://iplvr.it.ntnu.no

Service DNS: iplvr.it.ntnu.no

Traffic is allowed from NTNU’s internal network to reach your Docker containers on ports 80 (HTTP) and 443 (HTTPS).

## Where the data lives

All persistent data is in named Docker volumes (see `docker-compose.yml`):

| Volume | Contents |
|---|---|
| `ragdoll_keycloak_data` | Keycloak: user accounts, passwords, realm settings |
| `ragdoll_mongodb_data` | MongoDB: agents, RAGdoll user records, documents, chunks, progress |
| `ragdoll_faiss_indices` | FAISS vector indexes (can be rebuilt from MongoDB with `scripts/rebuild_faiss_index.py --all`) |

`docker compose down` and `docker compose up -d --build` (what the deploy does) keep these volumes. **Never run `docker compose down -v` or `docker volume prune` on the server**: that deletes them.

Keycloak imports `keycloak/realm-ragdoll.json` only when the `ragdoll` realm does not exist yet. On an existing server the import is skipped, so users are never overwritten, but changes to that file must be applied by hand in the Keycloak admin console.

### Admin role

Admins need the `ragdoll-admin` realm role. On an existing server, create it once: Keycloak admin console → realm `ragdoll` → Realm roles → Create role → name `ragdoll-admin`. Assign it to each admin under Users → the user → Role mapping → Assign role. Unassigning it removes admin access from the user's next token.

### Admin API client (disabling users)

Admins disable and enable users through the Keycloak admin API, using a service-account client that can only view and manage users. New installs get the client `ragdoll-admin-api` from `keycloak/realm-ragdoll.json` with the placeholder secret `ragdoll-admin-api-secret`; regenerate it (Clients → `ragdoll-admin-api` → Credentials → Regenerate) before using it. On an existing server, create it once:

1. Keycloak admin console → realm `ragdoll` → Clients → Create client. Client ID `ragdoll-admin-api`, type OpenID Connect.
2. Turn on Client authentication and Service accounts roles. Turn off Standard flow and Direct access grants.
3. Service accounts roles tab → Assign role → filter by clients → assign `realm-management` `view-users` and `manage-users`. Nothing else.
4. Credentials tab → copy the client secret.
5. In the server's `.env`, set:
   ```
   KEYCLOAK_ADMIN_CLIENT_ID=ragdoll-admin-api
   KEYCLOAK_ADMIN_CLIENT_SECRET=<the secret>
   ```
   Optional: `KEYCLOAK_ADMIN_BASE_URL` (default `KEYCLOAK_BASE_URL`, `http://keycloak:8080` in compose) and `KEYCLOAK_ADMIN_TIMEOUT_SECONDS` (default 10).
6. Restart the backend.

Without these variables, disabling or enabling a Keycloak user and the admins list return 503 "User disabling is not configured on this server". Users of other providers can still be disabled; that only sets RAGdoll's own flag.

## Back up before every deploy

Run from the directory containing `docker-compose.yml` on the server:

```sh
# 1. MongoDB (consistent online dump)
docker compose exec mongodb mongodump --archive=/tmp/pre-deploy.archive \
  -u admin -p "$MONGODB_ROOT_PASSWORD" --authenticationDatabase admin
docker compose cp mongodb:/tmp/pre-deploy.archive ./backup-$(date +%F)-mongo.archive

# 2. Keycloak users and realm (stop it briefly for a clean copy)
docker compose stop keycloak
docker run --rm -v ragdoll_keycloak_data:/data -v "$PWD":/backup alpine \
  tar czf /backup/backup-$(date +%F)-keycloak.tgz -C /data .
docker compose start keycloak
```

Keep the files somewhere other than the server as well.

## Restore

```sh
# MongoDB: replaces the dumped databases
docker compose cp ./backup-YYYY-MM-DD-mongo.archive mongodb:/tmp/restore.archive
docker compose exec mongodb mongorestore --drop --archive=/tmp/restore.archive \
  -u admin -p "$MONGODB_ROOT_PASSWORD" --authenticationDatabase admin

# Keycloak: replaces all Keycloak data
docker compose stop keycloak
docker run --rm -v ragdoll_keycloak_data:/data -v "$PWD":/backup alpine \
  sh -c "rm -rf /data/* && tar xzf /backup/backup-YYYY-MM-DD-keycloak.tgz -C /data"
docker compose start keycloak
```
