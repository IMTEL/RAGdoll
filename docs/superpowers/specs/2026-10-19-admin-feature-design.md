# Admin feature: design

Date: 2026-10-19. Repos: RAGdoll (backend) and RAGdollConfig (admin web app), branch `admin-feature` in both, created from `main`.

## Why

Today nobody can administer RAGdoll as a whole. Every user only sees the agents they own or collaborate on, and users can only be managed through the Keycloak admin console. When a teacher leaves, has an agent that misbehaves, or leaks an access key, someone needs to step in without editing MongoDB by hand. An admin should be able to see the whole system and act on it, **without being able to read anyone's content**.

## Goals

1. Admins can **see** every agent, every user and every document's metadata.
2. Admins can **act**:
   - transfer an agent to a new owner;
   - add or remove collaborators;
   - disable, re-enable or delete an agent;
   - revoke an agent's access keys;
   - disable or re-enable a user.
3. Every admin action is recorded in an **audit log** that admins can read but nobody can edit through the app.
4. All of it is enforced **on the server**. Hiding things in the UI is never the protection.

## Non-goals (v1)

- **Usage numbers** (requests per agent, last active, error counts). They need new tracking and are a likely v2.
- **Managing who is an admin** inside RAGdoll. That stays in Keycloak.
- Editing an agent's content: prompts, roles, documents, model settings.
- Impersonating a user.

## Anti-goals: an admin must never see

These are hard requirements. Each must have a test that fails if the value appears in any admin API response.

- Document contents: chunk text, extracted text, or the files themselves.
- Prompts: agent and role prompt text (personas, system prompts, behaviour rules), function/tool definitions' instructions, and game/scene context.
- Conversations: chat logs, questions, answers. They aren't stored server-side today, and admin endpoints must not add any way to see them.
- Training-session progress entries (task descriptions can contain user content).
- Access-key secrets: the plaintext, `key_hash`, `key_encrypted`. The reveal endpoint stays limited to owners and collaborators, never admins acting as admins.
- Provider API keys, in decrypted or encrypted form.

## Who is an admin

- A Keycloak **realm role named `ragdoll-admin`**, assigned to people in the Keycloak admin console.
- Add the role to `keycloak/realm-ragdoll.json` so new setups have it. Existing realms need it added by hand (or later via keycloak-config-cli); document this in the release notes and deploy guide.
- The backend decides from the **validated access token**: `realm_access.roles` contains `ragdoll-admin`. Check this on every admin request; never cache it in the app's user record. The role can be removed in Keycloak at any time, and the next token without it must lose admin access.
- Admin routes accept **user tokens only**. Access keys are always rejected (403).
- An admin is otherwise a normal user. Their own agents behave as before.

## What an admin can see

**Agents (list and detail):**
- id, name, description, owner, collaborators;
- created and updated dates if available;
- disabled state;
- LLM and embedding provider and model names;
- `knowledge_scope` and `on_retrieval_error`;
- role **names** only;
- the documents: name, kind, size and upload date if stored, chunk count, owning agent;
- access keys: id, name, prefix, expiry, created, last use, `view_once`/revealable flags;
- whether a provider key is set or invalid (the existing `has_*`/`*_invalid` flags).

**Users (list and detail):**
- id, name, email, auth provider;
- the agents they own and the agents they collaborate on;
- disabled state;
- whether they hold `ragdoll-admin`. That has to come from Keycloak, so show it where it's cheap; if it is expensive, a read-only "Admins" list taken from the Keycloak role's members is enough.

**Audit log:** a reverse-chronological list, filterable by actor, action and target.

Lists need search and pagination. A few hundred agents and users is the realistic scale.

## What an admin can do

Each action writes an audit entry: actor id and email, action, target type and id, a short non-sensitive summary (e.g. "owner A → B"), timestamp, outcome.

1. **Transfer ownership** of an agent to another existing user.
   - The previous owner is removed as owner. By default they become a collaborator, and the admin can untick that.
   - Stored provider-key references (`llm_api_key_id` / `embedding_api_key_id`) belong to the old owner's stored keys and stop resolving after the transfer. The UI must warn about this, and the agent then shows the existing "key needs re-entry" state.
2. **Add or remove a collaborator.**
3. **Disable / enable an agent.**
   - A disabled agent rejects every call made with its access keys and every chat request.
   - The owner still sees it in their list as disabled, can't use it for chat, and can't re-enable it themselves.
   - Pick a clear status code (403 with a "disabled by an administrator" detail is fine).
4. **Delete an agent:**
   - Removes the agent, its documents, chunks (MongoDB) and FAISS vectors, and its progress/upload records.
   - Removes it from every user's owned/collaborating lists.
   - Requires typing the agent's name to confirm in the UI. The API takes an explicit confirmation field too.
   - The deletion is irreversible; the audit entry keeps the name and id.
5. **Revoke access keys:** one, or all for an agent. This reuses the existing atomic `$pull`.
6. **Disable / enable a user:**
   - Set `enabled=false` in Keycloak through its admin API, so they can't log in. Use a dedicated Keycloak **service-account client** whose only permissions are `view-users` and `manage-users` in the `ragdoll` realm. Its credentials go in `.env`.
   - Also mark the user disabled in RAGdoll's own record, so existing sessions and tokens are rejected by the backend immediately and not only after the token expires.
   - Disabling does not delete the user's agents.

## Safeguards

- **No self-lockout:** an admin can't disable their own user. Admin membership isn't editable in RAGdoll at all.
- **Confirmations:** deletion needs the name typed in. Disabling a user and transferring ownership show a confirm step.
- **Audit log:** append-only from the app's point of view: no update or delete endpoints. Store it in its own MongoDB collection with an index on time.
- **Narrow responses:** every admin response uses dedicated response models built from an allowlist of fields. Never dump an `Agent` or `User` model and strip fields afterwards.
- **No sensitive logging:** admin actions are logged without secrets or content, following the existing logging rules.

## Admin app (RAGdollConfig)

- An **"Admin" section** in the sidebar, visible only when the logged-in user has `ragdoll-admin`. The app reads this from the session or from a backend "who am I" endpoint, not by guessing.
- Pages: Agents (list → detail with actions), Users (list → detail with actions), Audit log.
- Follow the app's existing layout, components and API proxy pattern: Next API routes forward the session token, and a 401 sends the user to login.
- Hiding the section is convenience only. The backend enforces everything.

## Constraints

- Backend: FastAPI + pymongo DAOs, following the existing DAO pattern: an interface, a MongoDB implementation, a mock in `tests/mocks`.
- Tests run offline with mongomock. The Keycloak admin API is mocked in tests and never called for real.
- TDD for backend behaviour. Include the anti-goal tests: plant sentinel values in prompts, chunks, keys and progress, then assert no admin endpoint returns them.
- New env vars go in `.env.example` and the release notes: the Keycloak service-account client id, secret and realm.
- Existing behaviour for non-admins must not change.

## Decisions from the builder check (user, 2026-10-19)

1. **Admins may make themselves collaborators or owners** through the admin actions, for example to reproduce a reported bug. The anti-goals apply to the admin endpoints, not to an admin who has deliberately joined an agent through the normal membership.
   - Every such action is audited, and an admin acting on themselves is flagged in the entry.
   - The release notes and admin UI must say plainly that joining an agent gives normal access to its content.
2. **Disabled agent: owners can fix it, but nobody can use it.**
   - Blocked while disabled: chat (all `/api/chat/ask*` and speech routes for that agent), every access-key call for that agent, creating access keys (including `chat-accesskey` minting), and revealing keys.
   - Still allowed for owners and collaborators: editing config, uploading and deleting documents, revoking keys, managing collaborators, leaving the agent, and deleting it.
   - Only an admin can re-enable it. Owners can't change the disabled flag through the normal update route; it needs a field owners cannot write.
3. **Disabled user: their agents keep working.** Only the person is locked out of the admin app and the API. Access keys of agents they own keep working until an admin transfers or disables those agents. The admin user page should show "this user owns N agents still in use" and link to transfer.

## Decided by Claude after the builder check

- **Deleting an agent always does the full cleanup:** documents, chunks, FAISS vectors, progress and upload records, and membership entries, whether an owner or an admin deletes it. Today an owner delete leaves orphaned data, which is a bug. One shared deletion service is used by both routes. This changes owner deletes only by removing the leftover data.
- **Disabled flag storage:** a new field (e.g. `disabled_by_admin`), not the unused `Agent.status`. The normal agent update route ignores it.

## Left to the builder

Endpoint paths and shapes, pagination style, UI layout details, and how to look up role membership efficiently.

## Decided by Claude, not the user

- No usage numbers in v1.
- The previous owner becomes a collaborator by default on transfer.
- A disabled agent returns 403 with a clear detail.
- User disabling goes through a Keycloak service account, plus a RAGdoll-side flag for immediate effect.
