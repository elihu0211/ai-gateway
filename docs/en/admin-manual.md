# Administrator guide: tenants and keys

**English** · [繁體中文](../zh-TW/admin-manual.md)

For the person who holds administrator access and issues keys. From signing in to a leaked key, every task is shown in the UI and through the API; use either. It assumes the server is set up as in [server deployment](deploy-server.md). Whoever receives a key reads the [tenant guide](tenant-guide.md).

| Task | Section |
| :--- | :--- |
| Sign in and prepare the command window | [1. Before you start](#1-before-you-start) |
| Stop sharing `admin` | [2. Switch to a personal administrator account](#2-switch-to-a-personal-administrator-account) |
| Onboard a tenant | [3. Create a tenant](#3-create-a-tenant) → [4. Issue a key](#4-issue-a-key) → [5. Open the documents API](#5-open-the-documents-api) → [6. Check and hand over](#6-check-and-hand-over) |
| See who used how much | [7. Usage and logs](#7-usage-and-logs) |
| Change limits, replace a key | [8. Adjust and rotate](#8-adjust-and-rotate) |
| Pause, revoke, offboard | [9. Block and delete](#9-block-and-delete) |
| A key has leaked | [10. When a key leaks](#10-when-a-key-leaks) |
| Other | [11. When a tenant needs a UI account](#11-when-a-tenant-needs-a-ui-account), [12. How far the separation goes](#12-how-far-the-separation-goes) |

Checking the services, updates and backups are in [operations](operations.md).

> The steps were run against LiteLLM 1.114.3 without an enterprise licence. The screenshots are from 1.113.7 and 1.114.3 and all data in them is fictitious; `4900` in them is the test port they were taken on, your server is on `4000`.

## 1. Before you start

The admin UI and the management API are open on the server itself only. On your computer, open an SSH tunnel and leave the window open:

```bash
ssh -L 4000:127.0.0.1:4000 user@server
```

When port 4000 is taken on your computer, replace the first `4000` and use that port in the address.

### UI

1. In that SSH window, read the password of the shared account `admin`:

   ```bash
   security unlock-keychain && security find-generic-password -a "$USER" -s LITELLM_UI_PASSWORD -w
   ```

2. Open <http://127.0.0.1:4000/ui> in the browser on your computer.
3. Enter the user name and password and click **Login**.

![Sign-in page](../assets/admin/01-login.png)

The five menu items you will use:

![Side menu](../assets/admin/02-navigation.png)

| No. | Menu | Use |
| :--- | :--- | :--- |
| 1 | **Virtual Keys** | Issue and block keys |
| 2 | **Teams** | Tenants: model list, rate limit |
| 3 | **Internal Users** | Accounts of the admin UI |
| 4 | **Usage** | Usage totals |
| 5 | **Logs** | The outcome of every request |

### API

All API commands in this guide run in the same SSH window, on the server. Prepare it once:

```bash
cd ~/macos-ai-gateway && security unlock-keychain
```

```bash
MASTER_KEY=$(security find-generic-password -a "$USER" -s LITELLM_MASTER_KEY -w)
```

```bash
api() { curl -sS -H @- -H 'Content-Type: application/json' "http://127.0.0.1:4000$1" "${@:2}" <<<"Authorization: Bearer $MASTER_KEY"; echo; }
```

`api` sends the master key on standard input, so it does not show in the process list. `jq` comes with macOS 15 and later. Clear the variables when you are done:

```bash
unset MASTER_KEY TENANT_KEY
```

> [!CAUTION]
> The master key can do anything and has no rate limit. Never give it to a tenant, write it into a program or paste it into a chat.

## 2. Switch to a personal administrator account

`admin` is the shared bootstrap account, so nobody can tell who did what. Create an account for each administrator, then retire it.

### UI

1. **Internal Users** → **+ Invite User**.

   ![User list](../assets/admin/03-users.png)

2. Enter the email (1), choose **Admin** under **Global Proxy Role** (2) and click **Invite User** (3).

   ![Invite a user](../assets/admin/04-invite-user.png)

3. Click **Copy** to copy the invitation link. It is valid for 7 days; give it to that person only.

   ![Invitation link](../assets/admin/05-invitation-link.png)

4. Open the link in a private window and set a password: at least 12 characters with an upper-case letter, a lower-case letter, a digit and a symbol.
5. Log in once with the email and the new password. **Retire the shared account only when that works.**

When a password is set, LiteLLM sends the first 5 characters of its hash to haveibeenpwned.com to look for known breaches, and accepts the password when that service cannot be reached.

### API

```bash
USER_ID=$(api /user/new -d '{"user_email": "mei.lin@example.com", "user_role": "proxy_admin", "auto_create_key": false}' | jq -r .user_id)
```

```bash
api /invitation/new -d "{\"user_id\": \"$USER_ID\"}" | jq -r '"http://127.0.0.1:4000/ui/onboarding?invitation_id=" + .id'
```

This prints the invitation link. Continue with steps 4 and 5 above.

### Retire the shared account

This can only be done on the server:

```bash
echo 'DISABLE_ENV_LOGIN=true' >> "$HOME/Library/Application Support/macos-ai-gateway/settings.env"
```

```bash
scripts/service.sh restart
```

`admin` should no longer get in, and your account should. The master key is not affected. To undo it, delete that line and restart.

## 3. Create a tenant

A tenant (or a third party that integrates) is one **Team**. The team decides which models may be used and how many requests a minute, and it can be blocked as a whole.

### UI

1. **Teams** → **+ Create Team**.
2. Fill in the three fields below and leave the rest empty.

   | No. | Field | Value |
   | :--- | :--- | :--- |
   | 1 | **Team Name** | The tenant's name |
   | 2 | **Models** | Only what this tenant may use. Left empty, it can use no model at all |
   | 3 | **Requests per minute Limit (RPM)** | The limit of the whole tenant |

   ![Create a team](../assets/admin/06-create-team.png)

3. Scroll to the end and click **Create Team**. The new team is in the list (1).

   ![Team list](../assets/admin/07-teams.png)

4. Open it and check the rate limit (1) and the models (2).

   ![Team detail](../assets/admin/08-team-detail.png)

### API

With the made-up tenant `initech`; this keeps the team ID in `TEAM_ID`:

```bash
TEAM_ID=$(api /team/new -d '{"team_alias": "initech", "models": ["pp-ocr", "hybrid-ocr", "redact"], "rpm_limit": 120}' | jq -r .team_id) && echo "$TEAM_ID"
```

> [!WARNING]
> Always give `models` in the API. **A team created through the API without it may use every model**, the opposite of leaving the field empty in the UI.

In a new window later, find the team ID by name:

```bash
TEAM_ID=$(api /team/list | jq -r '.[] | select(.team_alias == "initech") | .team_id') && echo "$TEAM_ID"
```

The names of the models are in [Choosing an OCR model](ocr-models.md). A budget (Max Budget) has no effect: local models have no price, so spend stays 0.

## 4. Issue a key

Use one key for each purpose, so that a leak or a replacement does not touch other systems. **Give every key a team**: a key without one may use every model and has no tenant limit.

### UI

1. **Virtual Keys** → **+ Create New Key**.
2. Fill it in as follows.

   | No. | Field | Value |
   | :--- | :--- | :--- |
   | 1 | **Owned By** | **Service Account** |
   | 2 | **Team** | The tenant. Required |
   | 3 | **Service Account ID** | The key's name, such as `tenant-purpose`; it must not exist yet |
   | 4 | **Key Type** | **AI APIs**: it can only call models |

   ![Create a key](../assets/admin/10-create-key.png)

3. For an expiry date or limits of its own, open **Optional Settings**:

   | Field | Value |
   | :--- | :--- |
   | **Requests per minute Limit (RPM)** | For example `60` |
   | **Key Lifecycle** → **Expire Key** | For example `90d`; empty means it never expires |

4. Click **Create Key** (5).
5. Click **Copy Virtual Key**. **The key is shown only this once** (it is masked in the picture).

   ![The key is shown once](../assets/admin/11-key-created.png)

Back in the list, the new key (1) shows the tenant under **Team** and `–` under **User**.

![Key list](../assets/admin/12-keys.png)

> [!WARNING]
> Do not choose **Owned By: You** for a tenant's key. It would be filed under your own user, and once the documents API is open, different tenants would see each other's documents.

### API

```bash
api /key/generate -d "{\"team_id\": \"$TEAM_ID\", \"key_alias\": \"initech-app\", \"key_type\": \"llm_api\", \"rpm_limit\": 60, \"duration\": \"90d\"}" | jq '{key, key_alias, rpm_limit, max_parallel_requests, expires}'
```

```json
{
  "key": "sk-EXAMPLE-shown-only-once",
  "key_alias": "initech-app",
  "rpm_limit": 60,
  "max_parallel_requests": 16,
  "expires": "2027-03-30T07:39:32.437079Z"
}
```

### How the limits work

| Item | Rule |
| :--- | :--- |
| Models | A key without a list uses the team's. Naming a model outside that list does not make it callable |
| Requests a minute | Counted for the key and for the team; whichever is reached first answers 429 |
| A key without limits | Gets the [defaults](configuration.md#gateway-and-access): 600 requests a minute, 16 at a time |
| Expiry | An expired key answers 401 |

## 5. Open the documents API

Needed only when the tenant sends whole long documents ([`/v1/documents`](documents-api.md)). A key does not have this access by default.

### UI

1. **Virtual Keys** → the key → **Settings** (1) → **Edit Settings**.
2. Change **Allowed Routes** (2) to this line:

   ```text
   llm_api_routes, info_routes, /v1/documents, /v1/documents/*
   ```

3. Scroll to the end and click **Save Changes**.

![Open the documents API in the settings of a key](../assets/admin/16-key-routes.png)

### API

First find the **Key ID** by the key's name. It is a hash of the key, not the key itself, and later sections use it too:

```bash
KEY_ID=$(api "/key/list?key_alias=initech-app&return_full_object=true" | jq -r '.keys[0].token') && echo "$KEY_ID"
```

```bash
api /key/update -d "{\"key\": \"$KEY_ID\", \"allowed_routes\": [\"llm_api_routes\", \"info_routes\", \"/v1/documents\", \"/v1/documents/*\"]}" | jq '{key_alias, allowed_routes}'
```

### Share documents among keys, or get completion notices

Documents belong to the key's `user_id`; without one, each key sees only what it uploaded itself. Give a tenant's keys the same `user_id` when the tenant wants:

- several keys to see the same documents, or no interruption when a key is [rotated](#rotate)
- a [webhook](documents-api.md#webhooks) when a document is done

Choose a `user_id` that **belongs to this tenant only**. A Service Account key has none, so add it with a command:

```bash
api /key/update -d "{\"key\": \"$KEY_ID\", \"user_id\": \"initech\"}" | jq '{key_alias, user_id}'
```

**Set it before you hand the key over.** Set later, the key no longer sees the documents it uploaded before.

Then register the HTTPS address the tenant gave you, and send a test event:

```bash
scripts/webhook.sh set initech https://hooks.example.com/ocr
```

```bash
scripts/webhook.sh test initech
```

`set` does not print the signing secret but the `jq` command that reads it. Changing the address or the secret, and removing it, are in [webhooks of the documents API](documents-api.md#webhooks).

## 6. Check and hand over

### Check

With the tenant's key, confirm that only the intended models are listed. The key is not shown while you paste it:

```bash
read -rs "TENANT_KEY?Tenant key: " && echo
```

```bash
curl -sS -H @- http://127.0.0.1:4000/v1/models <<<"Authorization: Bearer $TENANT_KEY" | jq -r '.data[].id'
```

A model outside the list should answer 403:

```bash
curl -sS -o /dev/null -w '%{http_code}\n' -H @- http://127.0.0.1:4000/v1/ocr -F model=apple-vision -F file=@samples/hello.png <<<"Authorization: Bearer $TENANT_KEY"
```

If you opened the documents API, this should answer 200:

```bash
curl -sS -o /dev/null -w '%{http_code}\n' -H @- http://127.0.0.1:4000/v1/documents <<<"Authorization: Bearer $TENANT_KEY"
```

### Hand over

Send the key and everything else through **different channels**:

| What | How |
| :--- | :--- |
| The key, and the signing secret of a webhook | A one-time share link of a password manager, or in person. Not by email, chat or ticket |
| Service address, models, requests a minute, expiry, documents access or not | Any ordinary channel |
| The [tenant guide](tenant-guide.md); for those who write code also the [integration specification](integration-spec.md) | Fill in the table at the top of the specification first |

When the tenant is on another machine, [let other machines in](deploy-server.md#10-let-other-machines-in) first.

## 7. Usage and logs

Logs are kept for 90 days and **hold no images, text or recognition results**.

### UI

**Usage** shows totals: choose the time range (1), read total and failed requests (2); **Key Activity** (3) splits them by key.

![Usage](../assets/admin/15-usage.png)

**Logs** shows every request: status (1) and key name (2); **Filters** (3) narrows by team, key or status. When a tenant reports a problem, paste the `x-litellm-call-id` they gave you into **Search logs by ID** to find that request.

![Request logs](../assets/admin/14-logs.png)

### API

Dates and times are in UTC. Totals of one tenant for a period:

```bash
api "/team/daily/activity?team_ids=$TEAM_ID&start_date=2026-12-01&end_date=2026-12-31" | jq '.metadata | {total_api_requests, total_successful_requests, total_failed_requests}'
```

The latest failed requests:

```bash
api "/spend/logs/v2?team_id=$TEAM_ID&status_filter=failure&start_date=2026-12-01%2000:00:00&end_date=2026-12-31%2023:59:59&page_size=20" | jq -r '.data[] | [.startTime, .metadata.user_api_key_alias, .model, .request_id] | @tsv'
```

One request by its `x-litellm-call-id`:

```bash
api "/spend/logs/v2?request_id=PASTE_THE_ID&start_date=2026-12-01%2000:00:00&end_date=2026-12-31%2023:59:59" | jq '.data[] | {startTime, status, model, key: .metadata.user_api_key_alias}'
```

The logs have the status only, not the error text. Look for the cause in `gateway.log` by the time; what each status code means is in [troubleshooting](troubleshooting.md#status-codes).

## 8. Adjust and rotate

### Change models or limits

| For | UI | API |
| :--- | :--- | :--- |
| A tenant | **Teams** → the team → **Settings** → **Edit Settings** → change **Models** or **Requests per minute Limit (RPM)** → **Save Changes** | `api /team/update -d "{\"team_id\": \"$TEAM_ID\", \"rpm_limit\": 60}"` |
| One key | **Virtual Keys** → the key → **Settings** → **Edit Settings** → change **RPM Limit** or **Max Parallel Requests** → **Save Changes** | `api /key/update -d "{\"key\": \"$KEY_ID\", \"rpm_limit\": 60}"` |
| A later expiry for a key | The same, change **Expire Key** | `api /key/update -d "{\"key\": \"$KEY_ID\", \"duration\": \"90d\"}"`, counted from now |

### Rotate

**Regenerate key** in the UI is an enterprise feature and does not work here. Run the old and the new key side by side instead, and the tenant is not interrupted:

1. [Issue a new key](#4-issue-a-key) under a new name, such as `initech-app-2`, with the same access and limits.
2. Give it to the tenant and ask them to switch.
3. Check that nobody uses the old key any more: **Virtual Keys** → the old key → **Overview** → **Last used**, or:

   ```bash
   api "/key/list?team_id=$TEAM_ID&return_full_object=true&size=100" | jq -r '.keys[] | [.key_alias, .last_active, .expires] | @tsv'
   ```

4. [Delete the old key](#9-block-and-delete).

> [!IMPORTANT]
> When the tenant uses the documents API, the new key needs [the same `user_id`](#share-documents-among-keys-or-get-completion-notices) as the old one. Without it, the new key cannot see the old key's documents, and their results have to be fetched before the old key is deleted.

## 9. Block and delete

| Situation | Action | Reversible |
| :--- | :--- | :--- |
| Stop a key for now | Block the key | Yes |
| A key is no longer used | Delete the key | No |
| Pause a whole tenant | Block the team, API only | Yes |
| End the relationship | Delete the team; its keys stop working with it | No |

After that, calls answer 401; the [documents API](documents-api.md) accepts the key for up to 30 more seconds.

### UI

- **One key**: **Virtual Keys** → the key → **…** at the top right (1) → **Block key** or **Delete key** (2). Deleting asks you to type the key's name. **Unblock key** in the same menu restores a blocked key.

  ![Key actions](../assets/admin/13-key-actions.png)

- **A whole tenant**: **Teams** → **…** on that row → **Delete team**. The UI has no button to block a team.

  ![Team actions](../assets/admin/09-team-actions.png)

### API

| Task | Command |
| :--- | :--- |
| Block a key | `api /key/block -d "{\"key\": \"$KEY_ID\"}"` |
| Unblock a key | `api /key/unblock -d "{\"key\": \"$KEY_ID\"}"` |
| Delete a key | `api /key/delete -d '{"key_aliases": ["initech-app"]}'` |
| Block a tenant | `api /team/block -d "{\"team_id\": \"$TEAM_ID\"}"` |
| Unblock a tenant | `api /team/unblock -d "{\"team_id\": \"$TEAM_ID\"}"` |
| Delete a tenant | `api /team/delete -d "{\"team_ids\": [\"$TEAM_ID\"]}"` |
| Remove the tenant's webhook | `scripts/webhook.sh remove initech` |

Deleting a key or team **does not delete uploaded documents**; they are deleted when they expire (by default 24 hours after they are done). To delete them sooner, ask the tenant to call `DELETE /v1/documents/{id}` before you block the key. The master key cannot see a tenant's documents, so you cannot do it for them.

## 10. When a key leaks

Block first, investigate afterwards.

1. **Block it at once**, in the UI or through the API, as in the [previous section](#9-block-and-delete). The key's name is enough; you do not need the key itself.
2. **Issue a new one** to the tenant, as in [Issue a key](#4-issue-a-key). Do not unblock the old one.
3. **See what it was used for.** In **Logs**, choose the key under **Filters** and look for times, models, amounts and source IP addresses that are not the tenant's. Up to and including version 2.0.0, successful OCR and documents requests had no source IP address on record, so do not rely on it for that time.
4. **Judge the damage.**

   | Access of the key | What its finder can do |
   | :--- | :--- |
   | Models only | Send files of their own and use up the quota. They cannot see what the tenant sent |
   | Documents API too | Also list, read and delete the documents and results the key can see that have not expired. Tell the tenant |

5. **Delete the old key**, and ask the tenant to find the cause: a repository, front-end code, logs or a chat.

When it is the signing secret of a webhook that leaked, replace it with `scripts/webhook.sh set initech SAME_ADDRESS --rotate`.

## 11. When a tenant needs a UI account

A tenant only needs keys, so usually no account. If one is needed after all:

- **UI**: **Internal Users** → **+ Invite User**, with the role **Internal User** and no models.
- **API**: as in [section 2](#2-switch-to-a-personal-administrator-account), with `internal_user` as the `user_role`.

| Good to know | Explanation |
| :--- | :--- |
| A new account can use no model | Every model answers 403 to a personal key it creates; only keys that belong to a team work. The default is `default_internal_user_params` in `gateway/config.yaml`; models given while creating the account take precedence |
| The person has to reach the UI | That takes an SSH tunnel or WireGuard; Cloudflare Tunnel does not publish the UI |
| Accounts created before this default are not covered | Check them one by one, or run `api /user/update -d '{"user_id": "PASTE_USER_ID", "models": ["no-default-models"]}'` |

## 12. How far the separation goes

| Item | Today |
| :--- | :--- |
| Allowed models, keys, blocking | Per tenant |
| Requests a minute | Limited per team |
| Budget (`max_budget`) | **Has no effect**: spend stays 0 |
| Service queues | **Not per tenant**: all requests wait in one line; the rate limits of teams and keys are what hold one tenant back |
| Data | One database and one set of service processes; administrators see all usage |

These need a LiteLLM enterprise licence and do not work here: organizations (the level above teams), team administrators, key tags and Regenerate key. So you create and maintain every tenant.

When tenants must be fully apart (database, processes, machine), this is not enough: run one gateway for each.

Once a quarter, check that every key still has an owner and that the accounts of departed administrators are gone from **Internal Users**.
