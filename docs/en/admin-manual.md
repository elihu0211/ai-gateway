# Operations manual

**English** · [繁體中文](../zh-TW/admin-manual.md)

For the gateway administrator: administrator accounts, tenants, keys, blocking, logs and daily operations, screen by screen. It assumes the server is set up as in [server deployment](deploy-server.md). The same work with commands only is in [administrators and tenants](tenants.md).

> The screenshots are from LiteLLM 1.113.7 and all data in them is fictitious; buttons may sit elsewhere in another version. `4900` in the pictures is the test port they were taken on; your server is on `4000`.

| Task | Section |
| :--- | :--- |
| First sign-in, then your own account | [1](#1-sign-in-to-the-admin-ui), [2](#2-create-your-own-administrator-account) |
| Onboard a tenant or a third party | [3](#3-create-a-tenant), [4](#4-issue-a-key), [5](#5-let-a-key-use-the-documents-api), [6](#6-completion-notices-webhooks), [7](#7-hand-over-and-check) |
| Pause, revoke, offboard | [8](#8-block-and-revoke) |
| See who called what | [9](#9-usage-and-logs) |
| Daily and weekly work, updates, faults | [10](#10-daily-operations) |

## 1. Sign in to the admin UI

The UI listens on the server only. On your computer, open an SSH tunnel and keep the window open:

```bash
ssh -L 4000:127.0.0.1:4000 user@server
```

The first sign-in uses the shared `admin` account. Read its password in that SSH window:

```bash
security unlock-keychain && security find-generic-password -a "$USER" -s LITELLM_UI_PASSWORD -w
```

Open <http://127.0.0.1:4000/ui> on your computer, enter the name and password, and press **Login**.

![Sign-in page](../assets/admin/01-login.png)

The five menu items you will use:

![Side menu](../assets/admin/02-navigation.png)

| Mark | Menu | For |
| :--- | :--- | :--- |
| 1 | **Virtual Keys** | Issuing and blocking keys |
| 2 | **Teams** | Tenants: model list, rate limit |
| 3 | **Internal Users** | Accounts of the admin UI |
| 4 | **Usage** | Usage figures |
| 5 | **Logs** | The outcome of each request |

The red banner "Environment-credential login is enabled" says the shared account is still on; the next section deals with it.

## 2. Create your own administrator account

`admin` is a shared start-up account and does not show who did what. Give each administrator their own.

**Internal Users** → **+ Invite User**:

![User list](../assets/admin/03-users.png)

Enter the email (1), set **Global Proxy Role** to **Admin** (2), press **Invite User** (3).

![Invite a user](../assets/admin/04-invite-user.png)

Press **Copy** to copy the invitation link. It is valid for 7 days; give it to that person only.

![Invitation link](../assets/admin/05-invitation-link.png)

Open the link in a private window and set a password of at least 12 characters with upper case, lower case, a digit and a symbol. Sign in once with the email and the new password, and **retire the shared account only after that works**. On the server:

```bash
echo 'DISABLE_ENV_LOGIN=true' >> "$HOME/Library/Application Support/macos-ai-gateway/settings.env"
```

```bash
cd ~/macos-ai-gateway && security unlock-keychain && scripts/service.sh restart
```

`admin` should no longer be able to sign in. To undo, remove that line and restart.

## 3. Create a tenant

A tenant (or an integrating third party) is one **Team**: it sets which models may be used and how many requests a minute, and can be blocked as a whole.

**Teams** → **+ Create Team**, fill in three fields, scroll to the bottom and press **Create Team**:

![Create a team](../assets/admin/06-create-team.png)

| Mark | Field | What to enter |
| :--- | :--- | :--- |
| 1 | **Team Name** | The tenant's name |
| 2 | **Models** | Only what this tenant may use. **Do not leave it empty**: empty means every model |
| 3 | **Requests per minute Limit (RPM)** | Requests per minute for the whole tenant |

Leave the rest empty. A budget (Max Budget) does nothing for local models.

The new team appears in the list (1). **+ Create Team** (2) makes another.

![Team list](../assets/admin/07-teams.png)

Open the team to check the rate limit (1) and models (2); to change them, open the **Settings** tab (3).

![Team detail](../assets/admin/08-team-detail.png)

## 4. Issue a key

**Virtual Keys** → **+ Create New Key**:

![Create a key](../assets/admin/10-create-key.png)

| Mark | Field | What to enter |
| :--- | :--- | :--- |
| 1 | **Owned By** | **Service Account** |
| 2 | **Team** | The tenant. Required |
| 3 | **Service Account ID** | The key's name, e.g. `tenant-purpose` |
| 4 | **Key Type** | **AI APIs**: model calls only |
| 5 | **Create Key** | Create it |

Leave **Models** empty to inherit the team's list. Expiry and other limits are under **Optional Settings**.

> **Do not use "Owned By: You" for a tenant's key.** That files the key under your own user, and the [documents API](documents-api.md) decides by user who sees which documents: keys filed under you that have documents access see each other's documents even when they belong to different tenants.

The key is shown only this once. Press **Copy Virtual Key** and give it to the tenant over a secure channel (masked in the picture). Keep it at hand if the next section applies.

![The key is shown once](../assets/admin/11-key-created.png)

Back in the list, the new key (1) has the tenant as **Team** and `–` as **User**.

![Key list](../assets/admin/12-keys.png)

## 5. Let a key use the documents API

`/v1/documents` (asynchronous processing of whole PDFs) is granted separately: a key does not have it by default and the UI cannot give it. On the server, run this and paste the key (it is not echoed):

```bash
cd ~/macos-ai-gateway && security unlock-keychain && scripts/documents-key.sh grant
```

`granted.` means it is in effect. The key sees only the documents it uploaded itself.

## 6. Completion notices (webhooks)

A tenant who wants to be told when a document is done, or wants several keys to see the same documents, needs keys with a `user_id`. The UI cannot set it, so create them on the server. Choose a `user_id` that **belongs to this tenant only**.

The Team ID is in the **Teams** list: **…** on that row → **Copy team ID**:

![Team actions](../assets/admin/09-team-actions.png)

```bash
MASTER_KEY=$(security find-generic-password -a "$USER" -s LITELLM_MASTER_KEY -w)
```

```bash
api() { curl -sS -H @- -H 'Content-Type: application/json' "http://127.0.0.1:4000$1" "${@:2}" <<<"Authorization: Bearer $MASTER_KEY"; echo; }
```

```bash
api /key/generate -d '{"team_id": "PASTE_TEAM_ID", "key_alias": "initech-documents", "user_id": "initech", "allowed_routes": ["llm_api_routes", "info_routes", "/v1/documents", "/v1/documents/*"]}'
```

The `key` in the reply appears only once. Then register the HTTPS address the tenant gave you:

```bash
scripts/webhook.sh set initech https://hooks.example.com/ocr
```

It does not print the signing secret but the `jq` command that reads it; run that and hand the secret over like a key. Send a test event and ask the tenant to confirm it arrived and verified:

```bash
scripts/webhook.sh test initech
```

Changing the address or secret, listing and removing are in [webhooks of the documents API](documents-api.md#webhooks).

## 7. Hand over and check

With the tenant's key, confirm that only the intended models are listed:

```bash
read -rs "TENANT_KEY?Tenant key: " && echo
```

```bash
curl -sS -H @- http://127.0.0.1:4000/v1/models <<<"Authorization: Bearer $TENANT_KEY"
```

```bash
unset TENANT_KEY MASTER_KEY
```

Give the third party:

- the [integration specification](integration-spec.md) with the table at its top filled in (API address, models, limits, documents access, webhook, contact)
- [`gateway.yaml`](../openapi/gateway.yaml) (OpenAPI) and the [Postman collection](postman.md)
- the key and signing secret, sent **apart** from the specification

For calls from other machines, open the entry as in [let other machines in](deploy-server.md#10-let-other-machines-in).

## 8. Block and revoke

| Situation | Action | Reversible |
| :--- | :--- | :--- |
| A key may have leaked | Block it, then delete and reissue | Blocking yes, deleting no |
| Pause a whole tenant | Block the team (command) | Yes |
| End the relationship | Delete the team; its keys stop working with it | No |

To block or delete a key: **Virtual Keys** → the key → **…** at the top right (1) → **Block key** or **Delete key** (2). A blocked key gets 401 (the [documents API](documents-api.md) accepts it for up to 30 more seconds); **Unblock key** in the same menu restores it.

![Key actions](../assets/admin/13-key-actions.png)

Blocking a whole tenant has no button (define `MASTER_KEY` and `api` as in [section 6](#6-completion-notices-webhooks)):

```bash
api /team/block -d '{"team_id": "PASTE_TEAM_ID"}'
```

```bash
api /team/unblock -d '{"team_id": "PASTE_TEAM_ID"}'
```

To end the relationship use **Teams** → **…** → **Delete team**, and remove its webhook if it had one:

```bash
scripts/webhook.sh remove initech
```

Deleting a key or team does not delete uploaded documents; they are deleted when they expire. To delete them sooner, call `DELETE /v1/documents/{id}` with that key before blocking it (see [documents API](documents-api.md)).

## 9. Usage and logs

**Usage**: choose the time range (1), read total and failed requests (2); **Key Activity** (3) splits them by key. Local models have no price, so spend is always 0.

![Usage](../assets/admin/15-usage.png)

**Logs**: status (1) and key name (2) of each request; **Filters** (3) narrows by team, key or status. Logs are kept for 90 days and **hold no images, text or recognition results**.

![Request logs](../assets/admin/14-logs.png)

When a caller reports a problem, ask for the `x-litellm-call-id` response header and the time. What each status code means is in [troubleshooting](troubleshooting.md#status-codes).

## 10. Daily operations

Run these in `~/macos-ai-gateway` on the server; over SSH, `security unlock-keychain` first.

| When | What | Command |
| :--- | :--- | :--- |
| Daily | Are the services up, is a queue stuck | `scripts/service.sh status` |
| Weekly | Is there a new backup (made daily at 03:30) | `ls -lt "$HOME/Library/Application Support/macos-ai-gateway/backups" \| head -3` |
| After a change or a fault | A real recognition with every engine | `scripts/healthcheck.sh` |
| A new version | Update (services stop briefly; pick a quiet time) | `scripts/update.sh` |
| When needed | Back up now | `scripts/backup.sh` |

Details, automatic updates, restore and moving machines are in [operations](operations.md). Logs are in `~/Library/Logs/macos-ai-gateway/`; for faults follow [troubleshooting](troubleshooting.md).

Once a quarter check that every live key still has an owner, that accounts of departed administrators are gone (**Internal Users**), and that the salt key is also stored in a password manager.
