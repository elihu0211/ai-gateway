# 管理員手冊：租戶與金鑰

[English](../en/admin-manual.md) · **繁體中文**

給持有管理員權限、負責發金鑰的人。從登入到金鑰外洩，每件事都有「介面」與「API」兩種做法，擇一即可。前提是伺服器已照[伺服器部署](deploy-server.md)架好。拿到金鑰的人看[租戶手冊](tenant-guide.md)。

| 要做的事 | 章節 |
| :--- | :--- |
| 登入，準備好指令視窗 | [1. 開始之前](#1-開始之前) |
| 不再共用 `admin` | [2. 換成個人管理員帳號](#2-換成個人管理員帳號) |
| 開通一個租戶 | [3. 建立租戶](#3-建立租戶) → [4. 發金鑰](#4-發金鑰) → [5. 開通文件 API](#5-開通文件-api) → [6. 驗收與交付](#6-驗收與交付) |
| 看誰用了多少 | [7. 查用量與紀錄](#7-查用量與紀錄) |
| 改上限、換金鑰 | [8. 調整與輪替](#8-調整與輪替) |
| 暫停、撤銷、結束合作 | [9. 停用與刪除](#9-停用與刪除) |
| 金鑰外洩 | [10. 金鑰外洩時](#10-金鑰外洩時) |
| 其他 | [11. 租戶要介面帳號時](#11-租戶要介面帳號時)、[12. 隔離做到哪裡](#12-隔離做到哪裡) |

服務檢查、更新與備份在[維運](operations.md)。

> 步驟以 LiteLLM 1.114.3、沒有企業授權實跑驗證。畫面取自 1.113.7 與 1.114.3，資料全部虛構；圖裡的 `4900` 是擷圖用的測試埠，你的伺服器是 `4000`。

## 1. 開始之前

管理介面與管理 API 只開在伺服器本機。在自己的電腦開 SSH 通道，視窗保持開著：

```bash
ssh -L 4000:127.0.0.1:4000 使用者@伺服器
```

自己電腦的 4000 埠被佔用時，把第一個 `4000` 換成別的，網址跟著改。

### 介面

1. 在上面的 SSH 視窗讀出共用帳號 `admin` 的密碼：

   ```bash
   security unlock-keychain && security find-generic-password -a "$USER" -s LITELLM_UI_PASSWORD -w
   ```

2. 用自己電腦的瀏覽器開 <http://127.0.0.1:4000/ui>。
3. 輸入帳號與密碼，按 **Login**。

![登入畫面](../assets/admin/01-login.png)

左側選單常用的五項：

![左側選單](../assets/admin/02-navigation.png)

| 編號 | 選單 | 用途 |
| :--- | :--- | :--- |
| 1 | **Virtual Keys** | 發金鑰、停用金鑰 |
| 2 | **Teams** | 租戶：模型清單、速率上限 |
| 3 | **Internal Users** | 管理介面的帳號 |
| 4 | **Usage** | 用量統計 |
| 5 | **Logs** | 每一筆請求的結果 |

### API

本手冊的 API 指令都在同一個 SSH 視窗（伺服器上）執行。先做一次準備：

```bash
cd ~/macos-ai-gateway && security unlock-keychain
```

```bash
MASTER_KEY=$(security find-generic-password -a "$USER" -s LITELLM_MASTER_KEY -w)
```

```bash
api() { curl -sS -H @- -H 'Content-Type: application/json' "http://127.0.0.1:4000$1" "${@:2}" <<<"Authorization: Bearer $MASTER_KEY"; echo; }
```

`api` 從標準輸入送出主金鑰，所以主金鑰不會出現在行程清單。`jq` 是 macOS 15 起內建的。做完後清掉變數：

```bash
unset MASTER_KEY TENANT_KEY
```

> [!CAUTION]
> 主金鑰能做任何事，也不受速率限制。不要交給租戶，不要寫進程式，也不要貼到聊天室。

## 2. 換成個人管理員帳號

`admin` 是共用的啟動帳號，查不出是誰做的事。每位管理員各建一個，再停用它。

### 介面

1. **Internal Users** → **+ Invite User**。

   ![使用者清單](../assets/admin/03-users.png)

2. 填 Email（1），**Global Proxy Role** 選 **Admin**（2），按 **Invite User**（3）。

   ![邀請使用者](../assets/admin/04-invite-user.png)

3. 按 **Copy** 複製邀請連結。連結 7 天內有效，只給本人。

   ![邀請連結](../assets/admin/05-invitation-link.png)

4. 用無痕視窗開啟連結，設密碼：至少 12 字，要有大寫、小寫、數字和符號。
5. 用 Email 與新密碼登入一次。**登得進去才停用共用帳號。**

設密碼時，LiteLLM 會把密碼雜湊的前 5 碼送到 haveibeenpwned.com 查是否外洩；連不到該服務就放行。

### API

```bash
USER_ID=$(api /user/new -d '{"user_email": "mei.lin@example.com", "user_role": "proxy_admin", "auto_create_key": false}' | jq -r .user_id)
```

```bash
api /invitation/new -d "{\"user_id\": \"$USER_ID\"}" | jq -r '"http://127.0.0.1:4000/ui/onboarding?invitation_id=" + .id'
```

印出的就是邀請連結，接著做上面的第 4、5 步。

### 停用共用帳號

只能在伺服器上做：

```bash
echo 'DISABLE_ENV_LOGIN=true' >> "$HOME/Library/Application Support/macos-ai-gateway/settings.env"
```

```bash
scripts/service.sh restart
```

`admin` 應該登不進去，個人帳號可以。主金鑰不受影響。要復原就刪掉那一行再重啟。

## 3. 建立租戶

一個租戶（或一個串接的第三方）就是一個 **Team**。Team 決定能用哪些模型、每分鐘幾次，也能整個停用。

### 介面

1. **Teams** → **+ Create Team**。
2. 照下表填三項，其他留白。

   | 編號 | 欄位 | 怎麼填 |
   | :--- | :--- | :--- |
   | 1 | **Team Name** | 租戶名稱 |
   | 2 | **Models** | 只選這個租戶可以用的。留空的話，什麼模型都不能用 |
   | 3 | **Requests per minute Limit (RPM)** | 整個租戶每分鐘的請求上限 |

   ![建立 Team](../assets/admin/06-create-team.png)

3. 捲到最下面按 **Create Team**，清單會出現新的 Team（1）。

   ![Team 清單](../assets/admin/07-teams.png)

4. 點進去核對速率上限（1）與模型（2）。

   ![Team 明細](../assets/admin/08-team-detail.png)

### API

以虛構租戶 `initech` 為例，建立後把 Team ID 存進 `TEAM_ID`：

```bash
TEAM_ID=$(api /team/new -d '{"team_alias": "initech", "models": ["pp-ocr", "hybrid-ocr", "redact"], "rpm_limit": 120}' | jq -r .team_id) && echo "$TEAM_ID"
```

> [!WARNING]
> API 的 `models` 一定要給。**用 API 建立時漏掉它，代表全部模型都能用**，和介面留空的結果相反。

之後開新視窗時，用名稱找回 Team ID：

```bash
TEAM_ID=$(api /team/list | jq -r '.[] | select(.team_alias == "initech") | .team_id') && echo "$TEAM_ID"
```

可以填的模型名稱見[模型怎麼選](ocr-models.md)。預算（Max Budget）沒有作用：本地模型沒有定價，花費永遠是 0。

## 4. 發金鑰

一個用途一把金鑰，外洩或汰換時才不會牽連其他系統。**每一把都要指定 Team**：沒有 Team 的金鑰能用全部模型，也不受租戶上限。

### 介面

1. **Virtual Keys** → **+ Create New Key**。
2. 照下表填。

   | 編號 | 欄位 | 怎麼填 |
   | :--- | :--- | :--- |
   | 1 | **Owned By** | 選 **Service Account** |
   | 2 | **Team** | 該租戶。必填 |
   | 3 | **Service Account ID** | 金鑰名稱，例如 `租戶-用途`，不能和現有的重複 |
   | 4 | **Key Type** | **AI APIs**：只能呼叫模型 |

   ![建立金鑰](../assets/admin/10-create-key.png)

3. 要設到期日或這把金鑰自己的上限，展開 **Optional Settings**：

   | 欄位 | 怎麼填 |
   | :--- | :--- |
   | **Requests per minute Limit (RPM)** | 例如 `60` |
   | **Key Lifecycle** → **Expire Key** | 例如 `90d`；留空是永不過期 |

4. 按 **Create Key**（5）。
5. 按 **Copy Virtual Key**。**金鑰只顯示這一次**（畫面上的已遮蔽）。

   ![金鑰只顯示一次](../assets/admin/11-key-created.png)

回到清單，新金鑰（1）的 **Team** 是該租戶、**User** 是 `–`。

![金鑰清單](../assets/admin/12-keys.png)

> [!WARNING]
> 給租戶的金鑰不要選 **Owned By: You**。金鑰會掛在你自己的使用者底下，開通文件 API 後，不同租戶會看得到彼此的文件。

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

### 上限怎麼算

| 項目 | 規則 |
| :--- | :--- |
| 模型 | 金鑰沒指定時用 Team 的清單。指定清單以外的模型也呼叫不到 |
| 每分鐘請求數 | 金鑰與 Team 各算各的，先到的先擋，回 429 |
| 沒填上限的金鑰 | 套用[預設值](configuration.md#閘道與存取)：每分鐘 600 件、同時 16 件 |
| 到期 | 到期後回 401 |

## 5. 開通文件 API

租戶要送整份長文件（[`/v1/documents`](documents-api.md)）時才需要。金鑰預設沒有這個權限。

### 介面

1. **Virtual Keys** → 點金鑰 → **Settings**（1）→ **Edit Settings**。
2. **Allowed Routes**（2）改成下面這一行：

   ```text
   llm_api_routes, info_routes, /v1/documents, /v1/documents/*
   ```

3. 捲到最下面按 **Save Changes**。

![在金鑰設定裡開通文件 API](../assets/admin/16-key-routes.png)

### API

先用金鑰名稱找出 **Key ID**。它是金鑰的雜湊，不是金鑰本身，後面的章節也用它：

```bash
KEY_ID=$(api "/key/list?key_alias=initech-app&return_full_object=true" | jq -r '.keys[0].token') && echo "$KEY_ID"
```

```bash
api /key/update -d "{\"key\": \"$KEY_ID\", \"allowed_routes\": [\"llm_api_routes\", \"info_routes\", \"/v1/documents\", \"/v1/documents/*\"]}" | jq '{key_alias, allowed_routes}'
```

### 多把金鑰共用文件，或要完成通知

文件歸屬於金鑰的 `user_id`；沒有的話，每把金鑰只看得到自己上傳的。租戶有下列需求時，給它的金鑰同一個 `user_id`：

- 多把金鑰要互看文件，或[輪替金鑰](#輪替)時不想中斷
- 要在文件做完時收到 [webhook](documents-api.md#webhook)

`user_id` 取**只屬於這個租戶**的名稱。Service Account 金鑰沒有 `user_id`，用指令補上：

```bash
api /key/update -d "{\"key\": \"$KEY_ID\", \"user_id\": \"initech\"}" | jq '{key_alias, user_id}'
```

**在交付之前就設好。** 之後才設，這把金鑰先前上傳的文件就看不到了。

接著登記租戶提供的 HTTPS 網址，並送一次測試事件：

```bash
scripts/webhook.sh set initech https://hooks.example.com/ocr
```

```bash
scripts/webhook.sh test initech
```

`set` 不印出簽章密鑰，而是印出一行讀取它的 `jq` 指令。換網址、換密鑰與移除見[文件 API 的 webhook](documents-api.md#webhook)。

## 6. 驗收與交付

### 驗收

用租戶的金鑰確認只看得到該有的模型。貼上時畫面不顯示：

```bash
read -rs "TENANT_KEY?租戶金鑰: " && echo
```

```bash
curl -sS -H @- http://127.0.0.1:4000/v1/models <<<"Authorization: Bearer $TENANT_KEY" | jq -r '.data[].id'
```

清單以外的模型應回 403：

```bash
curl -sS -o /dev/null -w '%{http_code}\n' -H @- http://127.0.0.1:4000/v1/ocr -F model=apple-vision -F file=@samples/hello.png <<<"Authorization: Bearer $TENANT_KEY"
```

有開通文件 API 的，這行應回 200：

```bash
curl -sS -o /dev/null -w '%{http_code}\n' -H @- http://127.0.0.1:4000/v1/documents <<<"Authorization: Bearer $TENANT_KEY"
```

### 交付

金鑰和其他資料走**不同的管道**：

| 交什麼 | 怎麼交 |
| :--- | :--- |
| 金鑰；有 webhook 的另加簽章密鑰 | 密碼管理器的一次性分享連結，或當面交付。不要用 email、聊天室或工單 |
| 服務位址、可用模型、每分鐘上限、到期日、有沒有文件 API | 一般管道即可 |
| [租戶手冊](tenant-guide.md)；要寫程式串接的再加[串接規格書](integration-spec.md) | 規格書開頭的表先填好 |

租戶在別的機器上時，要先[讓其他機器連入](deploy-server.md#10-讓其他機器連入)。

## 7. 查用量與紀錄

紀錄保留 90 天，**不含影像、文字與辨識結果**。

### 介面

**Usage** 看總量：選時間區間（1），看請求總數與失敗數（2）；**Key Activity**（3）分金鑰看。

![用量](../assets/admin/15-usage.png)

**Logs** 看每一筆：狀態（1）、金鑰名稱（2），用 **Filters**（3）依 Team、金鑰或狀態篩選。租戶回報問題時，把對方給的 `x-litellm-call-id` 貼進 **Search logs by ID**，就是那一筆。

![請求紀錄](../assets/admin/14-logs.png)

### API

日期與時間都以 UTC 計。一個租戶這段期間的總數：

```bash
api "/team/daily/activity?team_ids=$TEAM_ID&start_date=2026-12-01&end_date=2026-12-31" | jq '.metadata | {total_api_requests, total_successful_requests, total_failed_requests}'
```

最近的失敗請求：

```bash
api "/spend/logs/v2?team_id=$TEAM_ID&status_filter=failure&start_date=2026-12-01%2000:00:00&end_date=2026-12-31%2023:59:59&page_size=20" | jq -r '.data[] | [.startTime, .metadata.user_api_key_alias, .model, .request_id] | @tsv'
```

用 `x-litellm-call-id` 找一筆：

```bash
api "/spend/logs/v2?request_id=貼上編號&start_date=2026-12-01%2000:00:00&end_date=2026-12-31%2023:59:59" | jq '.data[] | {startTime, status, model, key: .metadata.user_api_key_alias}'
```

紀錄只有狀態，沒有錯誤文字。原因用時間到 `gateway.log` 找，狀態碼的判讀見[故障排除](troubleshooting.md#呼叫時的狀態碼)。

## 8. 調整與輪替

### 改模型或上限

| 對象 | 介面 | API |
| :--- | :--- | :--- |
| 租戶 | **Teams** → 點 Team → **Settings** → **Edit Settings** → 改 **Models** 或 **Requests per minute Limit (RPM)** → **Save Changes** | `api /team/update -d "{\"team_id\": \"$TEAM_ID\", \"rpm_limit\": 60}"` |
| 一把金鑰 | **Virtual Keys** → 點金鑰 → **Settings** → **Edit Settings** → 改 **RPM Limit** 或 **Max Parallel Requests** → **Save Changes** | `api /key/update -d "{\"key\": \"$KEY_ID\", \"rpm_limit\": 60}"` |
| 金鑰延長到期 | 同上，改 **Expire Key** | `api /key/update -d "{\"key\": \"$KEY_ID\", \"duration\": \"90d\"}"`，從現在起算 |

### 輪替

介面的 **Regenerate key** 是企業版功能，這裡不能用。做法是新舊並行再汰換，租戶不會中斷：

1. 照[發金鑰](#4-發金鑰)建一把新的，用新名稱，例如 `initech-app-2`，權限與上限照舊。
2. 交給租戶，請對方換上。
3. 確認舊金鑰沒有人用了：**Virtual Keys** → 點舊金鑰 → **Overview** 的 **Last used**，或：

   ```bash
   api "/key/list?team_id=$TEAM_ID&return_full_object=true&size=100" | jq -r '.keys[] | [.key_alias, .last_active, .expires] | @tsv'
   ```

4. [刪除舊金鑰](#9-停用與刪除)。

> [!IMPORTANT]
> 租戶用文件 API 時，新金鑰要和舊的有[同一個 `user_id`](#多把金鑰共用文件或要完成通知)。沒有的話，新金鑰看不到舊金鑰的文件，刪除舊金鑰前要先把結果取完。

## 9. 停用與刪除

| 情況 | 做法 | 能復原 |
| :--- | :--- | :--- |
| 先擋下一把金鑰 | 停用金鑰（Block） | 可以 |
| 一把金鑰不再使用 | 刪除金鑰 | 不行 |
| 整個租戶暫停 | 停用 Team，只有 API | 可以 |
| 結束合作 | 刪除 Team，它的金鑰一併失效 | 不行 |

停用或刪除後，呼叫回 401；[文件 API](documents-api.md) 最多再接受 30 秒。

### 介面

- **一把金鑰**：**Virtual Keys** → 點金鑰 → 右上 **…**（1）→ **Block key** 或 **Delete key**（2）。刪除時要輸入金鑰名稱確認。恢復用同一個選單的 **Unblock key**。

  ![金鑰的動作選單](../assets/admin/13-key-actions.png)

- **整個租戶**：**Teams** → 該列的 **…** → **Delete team**。介面沒有停用 Team 的按鈕。

  ![Team 的動作選單](../assets/admin/09-team-actions.png)

### API

| 要做的事 | 指令 |
| :--- | :--- |
| 停用金鑰 | `api /key/block -d "{\"key\": \"$KEY_ID\"}"` |
| 恢復金鑰 | `api /key/unblock -d "{\"key\": \"$KEY_ID\"}"` |
| 刪除金鑰 | `api /key/delete -d '{"key_aliases": ["initech-app"]}'` |
| 停用租戶 | `api /team/block -d "{\"team_id\": \"$TEAM_ID\"}"` |
| 恢復租戶 | `api /team/unblock -d "{\"team_id\": \"$TEAM_ID\"}"` |
| 刪除租戶 | `api /team/delete -d "{\"team_ids\": [\"$TEAM_ID\"]}"` |
| 移除租戶的 webhook | `scripts/webhook.sh remove initech` |

刪除金鑰或 Team **不會刪掉已上傳的文件**，它們到期才自動刪除（預設完成後 24 小時）。要提早刪，請租戶在停用前自己呼叫 `DELETE /v1/documents/{id}`；主金鑰看不到租戶的文件，不能代勞。

## 10. 金鑰外洩時

先停用，再調查。

1. **立刻停用。** 照[上一節](#9-停用與刪除)，介面或 API 都可以；知道金鑰名稱就夠了，不需要金鑰本身。
2. **發一把新的**給租戶，照[發金鑰](#4-發金鑰)。不要恢復舊的。
3. **看它被用來做了什麼。** 在 **Logs** 用 **Filters** 選這把金鑰，找不是租戶送的時間、模型、數量與來源 IP。2.0.0 版（含）以前，成功的 OCR 與文件請求沒有記下來源 IP，那段期間不能靠它判斷。
4. **判斷影響範圍。**

   | 金鑰的權限 | 拿到的人能做什麼 |
   | :--- | :--- |
   | 只有模型 | 送自己的檔案、用掉額度。看不到租戶送過的內容 |
   | 有文件 API | 另外能列出、讀取與刪除它看得到、還沒到期的文件與結果。要通知租戶 |

5. **刪除舊金鑰**，並請租戶找出外洩的原因：版本庫、前端程式、日誌或聊天室。

外洩的是 webhook 簽章密鑰時，用 `scripts/webhook.sh set initech 原網址 --rotate` 換一把。

## 11. 租戶要介面帳號時

租戶只需要金鑰，通常不用帳號。真的要給時：

- **介面**：**Internal Users** → **+ Invite User**，角色選 **Internal User**，不要指定模型。
- **API**：同[第 2 節](#2-換成個人管理員帳號)，`user_role` 改成 `internal_user`。

| 要知道的事 | 說明 |
| :--- | :--- |
| 新帳號不能用任何模型 | 自己建的個人金鑰呼叫任何模型都回 403，只有屬於 Team 的金鑰能用。預設在 `gateway/config.yaml` 的 `default_internal_user_params`；建帳號時指定了模型，就以指定的為準 |
| 對方要連得到介面 | 需要 SSH 通道或 WireGuard；Cloudflare Tunnel 不公開介面 |
| 較早建立的帳號不受這個預設保護 | 逐一檢查，或執行 `api /user/update -d '{"user_id": "貼上user_id", "models": ["no-default-models"]}'` |

## 12. 隔離做到哪裡

| 項目 | 現況 |
| :--- | :--- |
| 可用模型、金鑰、停用 | 按租戶分開 |
| 每分鐘請求數 | 按 Team 限制 |
| 預算（`max_budget`） | **沒有作用**：花費永遠是 0 |
| 服務佇列 | **不分租戶**：全部請求排在同一隊，靠 Team 與金鑰的速率上限擋住單一租戶 |
| 資料 | 同一個資料庫與同一批服務行程；管理員看得到全部用量 |

需要 LiteLLM 企業授權、這裡不能用的：Organization（Team 上一層）、指定 Team 管理員、金鑰標籤、Regenerate key。所以租戶全部由你建立和維護。

租戶之間必須完全隔開（資料庫、行程、機器）時，這套做法不夠，要各架一套。

每季檢查一次：每把金鑰還有沒有主人、離職管理員的帳號是否已從 **Internal Users** 刪除。
