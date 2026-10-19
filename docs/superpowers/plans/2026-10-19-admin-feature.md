# Admin Feature Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let users with the Keycloak realm role `ragdoll-admin` see and act on all agents and users, without ever reading content or secrets, and record every admin action in an audit log.

**Architecture:**
- **Backend:** a new `/admin` FastAPI router guarded by a `require_admin` dependency that reads realm roles from the validated token on every request. Responses use dedicated allowlist models. Actions go through small service functions that write an audit entry to a new MongoDB collection.
- **Admin app:** an "Admin" section, shown only when `GET /admin/me` says the user is an admin. It talks to the backend through one catch-all proxy route.

**Tech Stack:** FastAPI, pydantic v2, pymongo DAOs (+ mongomock in tests), `requests` for the Keycloak admin REST API. Next.js 15 + React 19, @tanstack/react-query, shadcn/ui components, axios.

**Spec:** `docs/superpowers/specs/2026-10-19-admin-feature-design.md`. Read it; it is binding, including "Decisions from the builder check".

## Global Constraints

- **Branches:** `admin-feature` in RAGdoll (`C:\Users\tobia\Documents\RagdolProd\RAGdoll`) and RAGdollConfig (`C:\Users\tobia\Documents\RagdolProd\RAGdollConfig`). Never push or switch branches.
- **Commits:** plain imperative subject + why-body. **No `Co-Authored-By` or any Claude/AI attribution.** `git add` explicit paths only.
- **Never stage or edit these WIP files:**
  - RAGdoll: `docs/manuals/user_guide_agents_external_access.md`, `src/access_service/factory.py`, `src/models/chat/message.py`
  - RAGdollConfig: `src/content/user-guide.md`
- **Admin identity:**
  - The admin role name is exactly `ragdoll-admin`, read from the access token claim `realm_access.roles`.
  - It is checked on every admin request and never stored on the RAGdoll `User`.
  - Admin routes accept user tokens only. An access key or any non-JWT bearer gets **403**.
- **Response models:** every admin response is an explicit allowlist model. Never return `Agent`, `AgentPublic`, `User`, `Role`, `AgentFunction` or `AccessKey`.
- **Admin responses must never contain:**
  - Prompt and role text: `Agent.prompt`, `Role.description`.
  - Function details: `AgentFunction.call_instructions` / `explanation` / `example_output`.
  - Document text: chunk text.
  - Progress and upload entries.
  - Secrets: `key`, `key_hash`, `key_encrypted`, `llm_api_key`, `embedding_api_key`, user `api_keys`.
- **Audit:** every admin action writes exactly one audit entry. The audit log has no update or delete endpoint.
- **Non-admin behaviour is unchanged,** except two things:
  - deleting an agent (owner or admin) does the full cleanup (Task 5);
  - a disabled agent or disabled user is blocked as the spec describes (Tasks 4 and 7).
- **Tests:**
  - Offline: mongomock via `tests/conftest.py`; the Keycloak admin API is mocked.
  - Command: `RUNNING_TESTS=true OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 uv run pytest <paths> -q --no-cov -p no:cacheprovider`.
  - Run the full suite once per task; it was 586 passed and 2 skipped at branch start.
  - TDD: run the new test and see it fail before implementing.
- **Lint:** `uv run ruff check --no-fix <changed files>` + `uv run ruff format <changed files>`. For the frontend, `npx tsc --noEmit` passes and changed files add no new eslint errors.
- **Environment:** no Docker and no servers. A local backend (:8000) and admin dev server (:3000) are running; don't stop them. The machine is memory-constrained.

## Review Focus

1. **A token with no `realm_access` claim, or no `roles`** (normal users, other providers): treat as not admin, return **403**, never 500. *Test in Task 1.*
2. **The admin role is removed in Keycloak:** the next request whose token lacks the role gets 403. Nothing is cached on the user. *Test in Task 1.*
3. **Membership edge cases:**
   - Transfer to the current owner → 400.
   - Transfer to a current collaborator: they are moved out of `collaborating_agents`, with no duplicates.
   - Unknown user or agent id → 404.
   - The acting admin as target is allowed and flagged `self_action` (spec decision 1).
   *Tests in Task 6.*
4. **Deleting an agent with no documents, no FAISS files or no progress** succeeds, and deleting twice → second call 404. *Tests in Task 5.*
5. **The Keycloak admin API fails** (unreachable, timeout, user not found in Keycloak):
   - Disabling the user returns **502** with a readable message.
   - The RAGdoll flag is left unchanged.
   - An audit entry with `outcome="failure"` is written.
   *Test in Task 7.*

---

### Task 1: Admin identity (`require_admin`, `/admin/me`, realm role)

**Files:**
- Modify: `src/auth/auth_provider/base.py`, `src/auth/auth_provider/keycloak_auth_provider.py`
- Modify: `src/auth/auth_service/base.py`, `src/auth/auth_service/auth_service.py`, `src/auth/auth_service/open_auth_service.py`
- Modify: `src/utils/path_dependencies.py`
- Create: `src/routes/admin.py`; Modify: `src/main.py` (include the router next to the others)
- Modify: `keycloak/realm-ragdoll.json` (add `"roles": {"realm": [{"name": "ragdoll-admin", "description": "RAGdoll administrators"}]}`)
- Test: `tests/endpoints/test_admin_identity.py`; Modify: `tests/endpoints/conftest.py`, `tests/mocks/mock_auth_provider.py`

**Interfaces:**
- Produces:
  - `ADMIN_ROLE = "ragdoll-admin"` in `src/utils/path_dependencies.py`.
  - `AuthProvider.get_authenticated_user_with_roles(token: str) -> tuple[User | None, frozenset[str]]`. The base default returns `(self.get_authenticated_user(token), frozenset())`.
  - `KeycloakAuthProvider` overrides it with a single `_decode_token` call. The roles come from `claims.get("realm_access", {}).get("roles", [])`.
  - `KeycloakUserData` gains `roles: frozenset[str]`.
  - `BaseAuthService.get_authenticated_user_with_roles(authorize: str) -> tuple[User, frozenset[str]]`. `AuthService` delegates to the provider and raises `ValueError` like `get_authenticated_user` does. `OpenAuthService` returns `(mock_user, frozenset({ADMIN_ROLE}))`: in DISABLE_AUTH mode everyone already has full access.
  - Dependency `require_admin(authorize: Annotated[str, Depends(get_auth)]) -> User` in `path_dependencies.py`:
    - non-JWT-shaped → 403 `"Admin access requires a user login"`;
    - invalid token → 401 (same as `get_optional_user`);
    - role missing → 403 `"Admin role required"`.
  - The router is `APIRouter(prefix="/admin", tags=["Admin"])` in `src/routes/admin.py`.
  - `GET /admin/me` → `AdminMe { user_id: str, name: str|None, email: str|None, is_admin: bool }`. This endpoint uses `require_user` + the roles lookup, and **returns `is_admin=false` instead of 403** for non-admins, so the admin app can ask.
  - Test helpers in `tests/endpoints/conftest.py`:
    - `make_jwt(subject: str, roles: list[str] | None = None)` puts `{"sub", "realm_access": {"roles": roles}}` in the unsigned payload (omits `realm_access` when roles is None).
    - `AuthEnv.add_user(subject, roles=None, **fields)` returns `(user, token)`.
    - `_FakeIdentityProvider.get_authenticated_user_with_roles` decodes that payload.

- [ ] **Step 1: Write failing tests** in `tests/endpoints/test_admin_identity.py`:
  - `test_me_reports_admin_for_role_holder`: a user with `roles=["ragdoll-admin"]` → `GET /admin/me` 200, `is_admin is True`.
  - `test_me_reports_not_admin_without_role`: `roles=["other"]` → 200, `is_admin is False`.
  - `test_token_without_realm_access_is_not_admin` (Review Focus 1): token with no `realm_access` → `/admin/me` `is_admin is False`; a `require_admin` route (`GET /admin/audit`, added in Task 2; until then use a tiny test-only route registered in the test) → 403.
  - `test_access_key_rejected_on_admin_routes`: a valid access key as bearer → 403.
  - `test_role_removed_takes_effect_next_request` (Review Focus 2): the same user, first a token with the role (200), then a token without it → 403.
  - `test_realm_file_defines_admin_role`: load `keycloak/realm-ragdoll.json`, assert `ragdoll-admin` in the realm role names.
- [ ] **Step 2: Run them; expect failures** (404 `/admin/me`, missing helpers).
- [ ] **Step 3: Implement** the interfaces above. Mirror `auth_env`'s monkeypatching for the new `admin` routes module: patch `auth_service`, `user_dao` and `agent_dao` on it.
- [ ] **Step 4: Run new tests + full suite; all pass.**
- [ ] **Step 5:** Add to `docs/2026-10-18-review-fixes-release-notes.md` under a new "Admin feature" heading, and to `docs/manuals/deploy_on_server.md`: on an existing server, create realm role `ragdoll-admin` in the Keycloak console and assign it to admins.
- [ ] **Step 6: Commit** `Add the ragdoll-admin role check and /admin/me`.

### Task 2: Audit log

**Files:**
- Create: `src/models/admin.py`
- Create: `src/rag_service/dao/audit/__init__.py`, `base.py`, `mongodb_audit_dao.py`
- Create: `tests/mocks/mock_audit_dao.py`
- Modify: `src/rag_service/dao/factory.py`, `src/globals.py`, `src/config.py` (`MONGODB_AUDIT_COLLECTION`, default `audit_log`), `.env.example`
- Modify: `src/routes/admin.py`
- Test: `tests/test_audit_dao.py`, `tests/endpoints/test_admin_audit.py`

**Interfaces:**
- Consumes: `require_admin`, admin router (Task 1).
- Produces:
  - `AuditEntry` in `src/models/admin.py` (pydantic):
    - `id: str|None`, `timestamp: datetime` (aware UTC);
    - `actor_id: str`, `actor_email: str|None`;
    - `action: Literal["agent.disable", "agent.enable", "agent.delete", "agent.transfer_owner", "agent.add_collaborator", "agent.remove_collaborator", "agent.revoke_access_key", "agent.revoke_all_access_keys", "user.disable", "user.enable"]`;
    - `target_type: Literal["agent","user"]`, `target_id: str`, `target_name: str|None`;
    - `summary: str` (no secrets or content), `outcome: Literal["success","failure"]`, `self_action: bool = False`.
  - `AuditDAO` (abstract):
    - `add_entry(entry: AuditEntry) -> AuditEntry`
    - `list_entries(actor_id: str|None=None, action: str|None=None, target_id: str|None=None, skip: int=0, limit: int=50) -> tuple[list[AuditEntry], int]`, newest first, total = count before paging.
    - The Mongo implementation creates an index on `timestamp` (desc). `MockAuditDAO` keeps a list.
  - `get_audit_dao()` in the factory; `audit_dao` in `src/globals.py`.
  - `record_audit(actor: User, action, target_type, target_id, target_name, summary, outcome="success") -> AuditEntry` in `src/routes/admin.py`. It sets `self_action = (target_type == "user" and target_id == actor.id)`; Task 6 passes `self_action` explicitly for membership changes.
  - `GET /admin/audit?actor_id&action&target_id&skip=0&limit=50` → `AuditPage { items: list[AuditEntry], total: int }`. `limit` is clamped to 1..200.
  - There is no PUT/PATCH/DELETE on `/admin/audit`.

- [ ] **Step 1: Failing tests:**
  - DAO round trip, newest-first ordering, filters, paging total;
  - Mongo DAO creates the timestamp index;
  - the endpoint gives 403 for non-admins and 200 + filtered page for admins;
  - `test_audit_log_is_append_only`: `PUT`/`DELETE /admin/audit/...` → 404/405.
- [ ] **Step 2: Run; expect failures.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run new + full suite.**
- [ ] **Step 5: Commit** `Add an append-only audit log for admin actions`.

### Task 3: Admin read views for agents and users

**Files:**
- Modify: `src/models/admin.py` (response models)
- Create: `src/services/admin_views.py`
- Modify: `src/routes/admin.py`
- Modify: `src/rag_service/dao/user/base.py`, `mongodb_user_dao.py`, `tests/mocks/mock_user_dao.py` (add `list_users`)
- Modify: `src/rag_service/dao/context/base.py`, `mongodb_context_dao.py`, `tests/mocks/mock_context_dao.py` (add `count_chunks_by_document`)
- Test: `tests/endpoints/test_admin_views.py`

**Interfaces:**
- Produces:
  - `UserDao.list_users(search: str|None, skip: int, limit: int) -> tuple[list[User], int]`. Matches name or email case-insensitively.
  - `ContextDAO.count_chunks_by_document(agent_id: str) -> dict[str, int]`.
  - Models, every one an allowlist:
    - `AdminUserRef { id, name, email }`.
    - `AdminDocument { id, name, kind, size_bytes, created_at, updated_at, chunk_count }`.
    - `AdminAgentSummary { id, name, description, owner: AdminUserRef|None, collaborator_count: int, disabled: bool, llm_provider, llm_model, document_count: int, last_updated }`.
    - `AdminAgentDetail(AdminAgentSummary)` adds:
      - `collaborators: list[AdminUserRef]`, `role_names: list[str]`;
      - `embedding_model`, `knowledge_scope`, `on_retrieval_error`;
      - `has_llm_api_key`, `has_embedding_api_key`, `llm_api_key_invalid`, `embedding_api_key_invalid`;
      - `uses_stored_llm_key: bool`, `uses_stored_embedding_key: bool` (true when `*_api_key_id` is set);
      - `documents: list[AdminDocument]`, `access_keys: list[AccessKeyPublic]`.
    - `AdminUserSummary { id, name, email, auth_provider, disabled: bool, owned_agent_count, collaborating_agent_count }`.
    - `AdminUserDetail(AdminUserSummary)` adds `owned_agents: list[AdminAgentRef]` and `collaborating_agents: list[AdminAgentRef]`, where `AdminAgentRef { id, name, disabled }`.
    - `AdminAgentPage`, `AdminUserPage { items, total }`.
    - `disabled` reads the fields added in Tasks 4/7. Until those exist, use `getattr(x, "<field>", False)`, and Tasks 4/7 replace it.
  - Services in `admin_views.py`:
    - `list_agents(search, skip, limit) -> AdminAgentPage`: filter `agent_dao.get_agents()` by name, case-insensitive; at the expected scale of a few hundred this is fine.
    - `get_agent_detail(agent_id) -> AdminAgentDetail` (404 if missing).
    - `list_users(...)`, `get_user_detail(user_id)`.
    - The owner is the user from `user_dao.get_users_with_agent(agent_id)` whose `owned_agents` contains the id.
  - Routes, all `require_admin`: `GET /admin/agents`, `GET /admin/agents/{agent_id}`, `GET /admin/users`, `GET /admin/users/{user_id}`.

- [ ] **Step 1: Failing tests:**
  - Paging and search for both lists; detail contents; 404s; 403 for non-admin.
  - **`test_admin_responses_never_leak_content_or_secrets`:** create an agent with sentinel strings in:
    - `prompt` and a role `description`;
    - a function's `call_instructions`;
    - the provider keys;
    - a chunk's text (context DAO), a progress entry (progress DAO);
    - an access key created with `view_once=False`;
    - a user's stored api key.
    Call every admin GET endpoint (lists, details, audit) and assert none of the sentinels, and none of the strings `key_hash` / `key_encrypted` / `llm_api_key"` / `call_instructions`, appear in any response body.
- [ ] **Step 2: Run; expect failures.**
- [ ] **Step 3: Implement** (DAO methods in interface + Mongo + mock).
- [ ] **Step 4: Run new + full suite.**
- [ ] **Step 5: Commit** `Add admin views of all agents and users without content`.

### Task 4: Disable and enable agents

**Files:**
- Modify: `src/models/agent.py`
- Modify: `src/rag_service/dao/agent/base.py`, `mongodb_agent_dao.py`, `tests/mocks/mock_agent_dao.py`
- Modify: `src/access_service/access_service.py`, `src/routes/agents.py`, `src/routes/chat.py`, `src/routes/admin.py`
- Test: `tests/endpoints/test_admin_agent_disable.py`

**Interfaces:**
- Consumes: `record_audit` (Task 2), `require_admin` (Task 1).
- Produces:
  - `Agent.disabled_by_admin: bool = False`, on `Agent` only, not `AgentBase`.
  - `AgentPublic.disabled_by_admin: bool`, set in `from_agent`, so owners see the state.
  - `AgentDAO.set_disabled(agent_id: str, disabled: bool) -> bool` does a targeted `$set`.
  - `MongoDBAgentDAO.add_agent`'s update branch never writes `disabled_by_admin` (like `access_key`).
  - `update_agent` copies `existing_agent.disabled_by_admin`; `create_agent` forces `False`.
  - `DISABLED_DETAIL = "This agent has been disabled by an administrator"` in `src/routes/agents.py`.
  - Enforcement, each answering **403 with `DISABLED_DETAIL`**:
    - `AccessService.authenticate` returns False for a disabled agent. This covers every access-key path: `has_agent_call_access`, progress routes and `agent-info-by-accesskey`.
    - `_authorize_command` in `chat.py` raises for a disabled agent. This covers user callers on `ask`, `askWithSpeech`, `askTranscribe` and `askTranscribeWithSpeech`; check the last one is routed through it.
    - `new_access_key`, `chat_access_key` and `reveal_access_key` raise.
  - Still allowed for owners and collaborators (spec decision 2): `GET /agents/{id}`, update, upload and delete documents, revoke keys, collaborator management, leave, delete.
  - `POST /admin/agents/{agent_id}/disable` and `/enable` → `AdminAgentDetail`. Each audits `agent.disable` / `agent.enable`.

- [ ] **Step 1: Failing tests:**
  - disable → `/api/chat/ask` with a key is 403, and with the owner's bearer is 403;
  - creating, minting or revealing keys is 403;
  - owner GET/update/document upload/revoke/delete still succeed;
  - **an owner cannot clear the flag:** `update_agent` with `disabled_by_admin=false` in the body leaves it true;
  - enable restores chat;
  - audit entries are written;
  - non-admin → 403 on the admin endpoints.
- [ ] **Step 2: Run; expect failures.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run new + full suite.**
- [ ] **Step 5: Commit** `Let admins disable agents; owners can fix but not use them`.

### Task 5: Full-cleanup agent deletion (owner and admin)

**Files:**
- Create: `src/services/agent_deletion.py`
- Modify: `src/rag_service/dao/context/faiss_vector_store.py` (manager method)
- Modify: `src/rag_service/dao/progress/base.py`, `mongodb_progress_dao.py`, `tests/mocks/mock_progress_dao.py`
- Modify: `src/routes/agents.py` (`delete_agent` uses the service), `src/routes/admin.py`
- Test: `tests/test_agent_deletion.py`, `tests/endpoints/test_admin_agent_delete.py`

**Interfaces:**
- Produces:
  - `FAISSVectorStoreManager.delete_agent(agent_id: str) -> None`: under the agent lock, evict the cached store and unlink `get_index_path` / `get_metadata_path` if present. No error if they are missing.
  - `ProgressDAO.delete_for_agent(agent_id: str) -> int`: removes from both the progress and upload-task collections.
  - `delete_agent_completely(agent_id: str) -> bool` in `agent_deletion.py`:
    1. returns False if the agent doesn't exist;
    2. deletes each document via `get_document_dao().delete(doc.id)`, which already cascades to chunks and FAISS vectors;
    3. `FAISSVectorStoreManager().delete_agent`, then `progress_dao.delete_for_agent`;
    4. removes the id from every user's `owned_agents` / `collaborating_agents` (via `get_users_with_agent` + `set_user`);
    5. `agent_dao.delete_agent_by_id`.
    One failing document delete is logged by type and the rest continue, then the agent is still deleted.
  - Owner `DELETE /agents/{agent_id}` now calls the service. Its response and status are unchanged.
  - `DELETE /admin/agents/{agent_id}` with body `AdminDeleteAgentRequest { confirm_name: str }`:
    - 400 `"Type the agent's name exactly to confirm"` if the name doesn't match exactly;
    - 404 if missing;
    - 204 on success;
    - audits `agent.delete` with the name in `target_name`.

- [ ] **Step 1: Failing tests:**
  - after delete, no documents, chunks (context DAO), FAISS files (tmp dir), progress or upload records, or membership entries remain for the agent;
  - deleting an agent with nothing attached succeeds (Review Focus 4);
  - a second delete → 404;
  - wrong `confirm_name` → 400 and nothing deleted;
  - owner delete also cleans up;
  - the audit entry exists.
- [ ] **Step 2: Run; expect failures.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run new + full suite.**
- [ ] **Step 5: Commit** `Delete an agent's documents, vectors and progress with it`.

### Task 6: Ownership, collaborators and access-key revocation by admins

**Files:**
- Create: `src/services/admin_membership.py`
- Modify: `src/routes/admin.py`, `src/models/admin.py`
- Test: `tests/endpoints/test_admin_membership.py`

**Interfaces:**
- Produces:
  - Models:
    - `AdminTransferOwnerRequest { user_id: str, keep_previous_owner_as_collaborator: bool = True }`;
    - `AdminCollaboratorRequest { user_id: str }`.
  - `POST /admin/agents/{agent_id}/owner` → `AdminAgentDetail`:
    - 404 if the agent or user is unknown;
    - 400 `"User already owns this agent"`;
    - the new owner leaves `collaborating_agents` if present;
    - the previous owner loses ownership and is added as a collaborator when the flag is true;
    - audit `agent.transfer_owner`, summary `"owner <old email> → <new email>"`, `self_action = (user_id == actor.id)`.
  - `POST /admin/agents/{agent_id}/collaborators` and `DELETE /admin/agents/{agent_id}/collaborators/{user_id}`:
    - 400 if the user is the owner (add) or not a collaborator (remove);
    - audit with `self_action` as above.
  - `DELETE /admin/agents/{agent_id}/access-keys/{key_id}` (404 if unknown) and `DELETE /admin/agents/{agent_id}/access-keys` (all): use `access_service.revoke_key` / `revoke_keys`. Audit, but never put the key name or prefix in a way that reveals the secret; the name is fine.

- [ ] **Step 1: Failing tests:**
  - the Review Focus 3 cases;
  - transfer keeps or drops the old owner per the flag;
  - an admin adding themselves is allowed and the audit `self_action` is True;
  - the new owner can now `GET /agents/{id}` and the old owner (dropped) cannot;
  - an agent using a stored provider-key reference shows `llm_api_key_invalid` after transfer (spec: the UI warns about this);
  - revoke one and revoke all;
  - non-admin 403.
- [ ] **Step 2: Run; expect failures.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run new + full suite.**
- [ ] **Step 5: Commit** `Let admins transfer agents, manage collaborators and revoke keys`.

### Task 7: Disable and enable users (Keycloak + RAGdoll)

**Files:**
- Create: `src/auth/keycloak_admin.py`
- Modify: `src/models/users/user.py`, `src/utils/path_dependencies.py`, `src/routes/admin.py`, `src/config.py`, `src/globals.py`
- Modify: `keycloak/realm-ragdoll.json`, `.env.example`, `docs/manuals/deploy_on_server.md`, `docs/2026-10-18-review-fixes-release-notes.md`
- Test: `tests/test_keycloak_admin.py`, `tests/endpoints/test_admin_users.py`

**Interfaces:**
- Produces:
  - `User.disabled: bool = False`.
  - `get_optional_user` and `require_admin` reject a disabled user with **403** `"This account has been disabled"`. Use 403, not 401: the admin app turns 401 into a login loop.
  - Access keys of agents the disabled user owns keep working (spec decision 3).
  - Config:
    - `KEYCLOAK_ADMIN_CLIENT_ID` (default `""`), `KEYCLOAK_ADMIN_CLIENT_SECRET` (default `""`);
    - `KEYCLOAK_ADMIN_BASE_URL` (default `KEYCLOAK_BASE_URL`; the internal URL, e.g. `http://keycloak:8080` in compose);
    - `KEYCLOAK_ADMIN_TIMEOUT_SECONDS` (default `10`).
  - `KeycloakAdminClient(base_url: str, realm: str, client_id: str, client_secret: str, timeout: float)` in `keycloak_admin.py`:
    - `set_user_enabled(keycloak_user_id: str, enabled: bool) -> None`;
    - client-credentials token from `/realms/{realm}/protocol/openid-connect/token`, then `PUT /admin/realms/{realm}/users/{id}` with `{"enabled": enabled}`;
    - raises `KeycloakAdminError(message: str)` on HTTP error, timeout or 404;
    - module function `get_keycloak_admin_client() -> KeycloakAdminClient | None` returns None when id or secret is empty.
  - `POST /admin/users/{user_id}/disable` and `/enable` → `AdminUserDetail`:
    - 400 `"You can't disable your own account"`;
    - 404 if unknown;
    - for `auth_provider == "keycloak"`: if no client is configured → 503 `"User disabling is not configured on this server"`. Otherwise call Keycloak **first**; on `KeycloakAdminError` → 502 with the message, the RAGdoll flag unchanged, and audit with `outcome="failure"` (Review Focus 5). On success set `User.disabled` and audit.
    - for other providers: set the RAGdoll flag only. The response includes `keycloak_updated: bool`, so add that field to the response model for these two endpoints.
  - `KeycloakAdminClient.list_role_members(role: str) -> list[str]` returns Keycloak user ids, via `GET /admin/realms/{realm}/roles/{role}/users`.
  - `GET /admin/admins` → `list[AdminUserRef]`, read-only: the members of `ragdoll-admin` matched to RAGdoll users by `provider_user_id`. When the client isn't configured → 503 with the same message. There is no endpoint that changes admin membership.
  - Realm file:
    - client `ragdoll-admin-api`: confidential, `serviceAccountsEnabled: true`, `standardFlowEnabled: false`;
    - plus a `users` entry `service-account-ragdoll-admin-api` with `serviceAccountClientId: ragdoll-admin-api` and `clientRoles: {"realm-management": ["view-users", "manage-users"]}`.

- [ ] **Step 1: Failing tests:**
  - client: correct token request and PUT, timeout → `KeycloakAdminError` (mock `requests`);
  - endpoints: disable/enable flow; self-disable 400; not configured 503;
  - Keycloak failure → 502, flag unchanged, failure audit;
  - a disabled user's token gets 403 on `GET /agents`, and their agent's access key still chats (decision 3);
  - non-admin 403;
  - realm file defines the client and service-account roles.
- [ ] **Step 2: Run; expect failures.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run new + full suite.**
- [ ] **Step 5:** Document the env vars and the manual Keycloak steps for existing servers (create the client, enable its service account, assign `view-users` + `manage-users`, copy the secret into `.env`) in the deploy guide and release notes.
- [ ] **Step 6: Commit** `Let admins disable and re-enable users`.

### Task 8: Admin app — admin section, agents pages

**Files (RAGdollConfig):**
- Create: `src/app/api/admin/[...path]/route.ts`
- Modify: `src/app/(main)/layout.tsx` (lift `QueryClientProvider` here), `src/app/(main)/agents/layout.tsx` (drop its own provider)
- Create: `src/lib/admin.ts`
- Modify: `src/components/layouts/app-sidebar.tsx`
- Create: `src/app/(main)/admin/agents/page.tsx`, `src/app/(main)/admin/agents/[id]/page.tsx`
- Create: `src/components/ui/table.tsx` (shadcn table)

**Interfaces:**
- Consumes: the backend endpoints from Tasks 1–6.
- Produces:
  - **Catch-all proxy:** forwards `GET/POST/DELETE` + JSON body + query string to `${BACKEND_API_URL}/admin/<path>` with the session bearer, following the existing proxy pattern: null token → 401; pass the backend status and data through.
  - **`src/lib/admin.ts`:**
    - `useAdminMe()`: react-query on `/api/admin/me`, `staleTime` 60s;
    - typed fetchers mirroring the backend models;
    - `adminAction(method, path, body?)`, which invalidates the relevant queries.
  - **Sidebar:** a separate "Admin" group (Agents, Users, Audit log), rendered only when `useAdminMe().data?.is_admin`.
  - **Agents list:** search box, paginated table (name, owner, collaborators, disabled badge, documents, provider/model, last updated).
  - **Agent detail:**
    - read-only info, documents table and access-key table (prefix/name/expiry/last use);
    - actions: disable/enable, transfer owner (user search via the existing `/api/search-users`; checkbox "keep previous owner as collaborator", default on; a warning when `uses_stored_*_key`), add/remove collaborator, revoke key / revoke all, delete (a dialog requiring the agent name typed exactly);
    - a notice that adding yourself as collaborator gives normal access to the agent's content and is audited;
    - every action uses a confirm dialog (`alert-dialog`), and backend errors are shown inline;
    - a 403 page state "You need the ragdoll-admin role".

- [ ] **Step 1:** Implement the proxy and `useAdminMe`, and verify with `npx tsc --noEmit`.
- [ ] **Step 2:** Implement the sidebar gating and both agents pages.
- [ ] **Step 3: Verify:**
  - `npx tsc --noEmit` passes; eslint on the new and changed files adds no errors;
  - a no-cookie request to `/api/admin/me` returns 401 (curl against the running dev server on :3000).
- [ ] **Step 4: Commit** `Add the admin section with agent management`.

### Task 9: Admin app — users and audit log pages

**Files (RAGdollConfig):**
- Create: `src/app/(main)/admin/users/page.tsx`, `src/app/(main)/admin/users/[id]/page.tsx`, `src/app/(main)/admin/audit/page.tsx`
- Modify: `src/lib/admin.ts`

**Interfaces:**
- Consumes: Task 8's proxy, `src/lib/admin.ts`, backend Tasks 2, 3 and 7.
- Produces:
  - **Users list:** search, paginated, columns name/email/provider/disabled/owned/collaborating.
  - **User detail:**
    - owned and collaborating agents linking to the admin agent page;
    - "N agents still in use" when owned agents are active;
    - disable/enable with a confirm dialog, hidden for your own account;
    - shows the 502/503 messages from the backend.
  - **Audit log:** a filterable (actor, action, target id), paginated table, newest first, with a `self_action` badge.
  - **Users list header:** a read-only "Admins" panel from `GET /admin/admins`, with the note "Admin membership is managed in Keycloak". On 503, show the message.

- [ ] **Step 1:** Implement the users pages.
- [ ] **Step 2:** Implement the audit page.
- [ ] **Step 3: Verify:** `npx tsc --noEmit`; eslint on the changed files adds no errors.
- [ ] **Step 4: Commit** `Add admin pages for users and the audit log`.
