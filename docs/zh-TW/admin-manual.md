# 維運操作手冊

[English](../en/admin-manual.md) · **繁體中文**

給閘道管理員：照畫面完成管理員帳號、租戶、金鑰、停用、查紀錄與日常維運。前提是伺服器已照[伺服器部署](deploy-server.md)架好。同樣的事只用指令做，見[管理員帳號與租戶](tenants.md)。

> 畫面取自 LiteLLM 1.113.7，資料全部虛構；版本不同時按鈕位置可能略有差異。圖裡的 `4900` 是擷圖用的測試埠，你的伺服器是 `4000`。

| 要做的事 | 章節 |
| :--- | :--- |
| 第一次登入、換成個人帳號 | [1](#1-登入管理介面)、[2](#2-建立個人管理員帳號) |
| 開通一個租戶或第三方 | [3](#3-建立租戶)、[4](#4-發金鑰)、[5](#5-讓金鑰使用文件-api)、[6](#6-完成通知webhook)、[7](#7-交付與驗收) |
| 暫停、撤銷、結束合作 | [8](#8-停用與撤銷) |
| 查誰呼叫了什麼 | [9](#9-查用量與紀錄) |
| 每天、每週、更新與故障 | [10](#10-日常維運) |

## 1. 登入管理介面

介面只開在伺服器本機。在自己的電腦開 SSH 通道，視窗保持開著：

```bash
ssh -L 4000:127.0.0.1:4000 使用者@伺服器
```

第一次用共用帳號 `admin`。在這個 SSH 視窗讀密碼：

```bash
security unlock-keychain && security find-generic-password -a "$USER" -s LITELLM_UI_PASSWORD -w
```

自己電腦的瀏覽器開 <http://127.0.0.1:4000/ui>，輸入帳號與密碼，按 **Login**。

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

頂端紅色橫幅「Environment-credential login is enabled」是提醒共用帳號還開著，下一節處理。

## 2. 建立個人管理員帳號

`admin` 是共用的啟動帳號，查不出是誰做的事。每位管理員各建一個。

**Internal Users** → **+ Invite User**：

![使用者清單](../assets/admin/03-users.png)

填 Email（1），**Global Proxy Role** 選 **Admin**（2），按 **Invite User**（3）。

![邀請使用者](../assets/admin/04-invite-user.png)

按 **Copy** 複製邀請連結。連結 7 天內有效，只給本人。

![邀請連結](../assets/admin/05-invitation-link.png)

用無痕視窗開啟連結，設密碼：至少 12 字，要有大寫、小寫、數字和符號。再用 Email 與新密碼登入一次，**登得進去才停用共用帳號**。在伺服器上：

```bash
echo 'DISABLE_ENV_LOGIN=true' >> "$HOME/Library/Application Support/macos-ai-gateway/settings.env"
```

```bash
cd ~/macos-ai-gateway && security unlock-keychain && scripts/service.sh restart
```

用 `admin` 應該登不進去。要復原就刪掉那一行再重啟。

## 3. 建立租戶

一個租戶（或一個串接的第三方）就是一個 **Team**：它決定能用哪些模型、每分鐘幾次，也能整個停用。

**Teams** → **+ Create Team**，填三項後捲到最下面按 **Create Team**：

![建立 Team](../assets/admin/06-create-team.png)

| 編號 | 欄位 | 怎麼填 |
| :--- | :--- | :--- |
| 1 | **Team Name** | 租戶名稱 |
| 2 | **Models** | 只選這個租戶可以用的。**不要留空**，留空代表全部模型 |
| 3 | **Requests per minute Limit (RPM)** | 整個租戶每分鐘的請求上限 |

其他欄位留白。預算（Max Budget）對本地模型沒有作用。

清單出現新的 Team（1）。之後要再建，按 **+ Create Team**（2）。

![Team 清單](../assets/admin/07-teams.png)

點進 Team 核對速率上限（1）與模型（2）；要改，開 **Settings** 分頁（3）。

![Team 明細](../assets/admin/08-team-detail.png)

## 4. 發金鑰

**Virtual Keys** → **+ Create New Key**：

![建立金鑰](../assets/admin/10-create-key.png)

| 編號 | 欄位 | 怎麼填 |
| :--- | :--- | :--- |
| 1 | **Owned By** | 選 **Service Account** |
| 2 | **Team** | 該租戶。必填 |
| 3 | **Service Account ID** | 金鑰名稱，例如 `租戶-用途` |
| 4 | **Key Type** | **AI APIs**：只能呼叫模型 |
| 5 | **Create Key** | 建立 |

**Models** 留空就沿用 Team 的清單。到期日等其他限制在 **Optional Settings**。

> **給租戶的金鑰不要選「Owned By: You」。** 那會把金鑰掛在你自己的使用者底下，而[文件 API](documents-api.md) 以使用者區分誰看得到哪些文件：同掛在你名下、又有文件權限的金鑰，即使屬於不同租戶，也看得到彼此的文件。

金鑰只顯示這一次。按 **Copy Virtual Key**，經安全管道交給租戶（畫面上的金鑰已遮蔽）。下一節要授權文件 API 時，也要趁現在留著。

![金鑰只顯示一次](../assets/admin/11-key-created.png)

回到清單，新金鑰（1）的 **Team** 是該租戶、**User** 是 `–`。

![金鑰清單](../assets/admin/12-keys.png)

## 5. 讓金鑰使用文件 API

整份 PDF 的非同步處理（`/v1/documents`）要另外授權，金鑰預設沒有，介面也給不了。在伺服器上執行，貼上剛才的金鑰（畫面不顯示）：

```bash
cd ~/macos-ai-gateway && security unlock-keychain && scripts/documents-key.sh grant
```

出現 `granted.` 即生效。這把金鑰只看得到自己上傳的文件。

## 6. 完成通知（webhook）

租戶要在文件處理完時收到通知，或要多把金鑰互看文件時，金鑰要帶 `user_id`。介面做不到，在伺服器上用指令建。`user_id` 取一個**只屬於這個租戶**的名稱。

Team ID 在 **Teams** 清單該列的 **…** → **Copy team ID**：

![Team 的動作選單](../assets/admin/09-team-actions.png)

```bash
MASTER_KEY=$(security find-generic-password -a "$USER" -s LITELLM_MASTER_KEY -w)
```

```bash
api() { curl -sS -H @- -H 'Content-Type: application/json' "http://127.0.0.1:4000$1" "${@:2}" <<<"Authorization: Bearer $MASTER_KEY"; echo; }
```

```bash
api /key/generate -d '{"team_id": "貼上TeamID", "key_alias": "initech-documents", "user_id": "initech", "allowed_routes": ["llm_api_routes", "info_routes", "/v1/documents", "/v1/documents/*"]}'
```

回應裡的 `key` 只出現這一次。再登記租戶提供的 HTTPS 網址：

```bash
scripts/webhook.sh set initech https://hooks.example.com/ocr
```

它不直接印出簽章密鑰，而是印出一行讀取它的 `jq` 指令；執行後把密鑰和金鑰一樣經安全管道交給租戶。然後送一次測試事件，請對方確認收到且驗章通過：

```bash
scripts/webhook.sh test initech
```

改網址或換密鑰、列出與移除，見[文件 API 的 webhook](documents-api.md#webhook)。

## 7. 交付與驗收

用租戶的金鑰確認只看得到該有的模型：

```bash
read -rs "TENANT_KEY?租戶金鑰: " && echo
```

```bash
curl -sS -H @- http://127.0.0.1:4000/v1/models <<<"Authorization: Bearer $TENANT_KEY"
```

```bash
unset TENANT_KEY MASTER_KEY
```

交給串接方：

- [第三方串接規格書](integration-spec.md)，開頭的表填好（API 位址、模型、上限、文件權限、webhook、聯絡人）
- [`gateway.yaml`](../openapi/gateway.yaml)（OpenAPI）與 [Postman 集合](postman.md)
- 金鑰與簽章密鑰，和規格書**分開**傳

其他機器要連得到，入口照[讓其他機器連入](deploy-server.md#10-讓其他機器連入)開。

## 8. 停用與撤銷

| 情況 | 做法 | 能復原 |
| :--- | :--- | :--- |
| 一把金鑰可能外洩 | 停用（Block），確認後刪除並重發 | 停用可以，刪除不行 |
| 整個租戶暫停 | 停用 Team（指令） | 可以 |
| 結束合作 | 刪除 Team，它的金鑰一併失效 | 不行 |

停用或刪除一把金鑰：**Virtual Keys** → 點金鑰 → 右上 **…**（1）→ **Block key** 或 **Delete key**（2）。停用後呼叫回 401（[文件 API](documents-api.md) 最多再接受 30 秒）；同一個選單的 **Unblock key** 恢復。

![金鑰的動作選單](../assets/admin/13-key-actions.png)

停用整個租戶沒有介面按鈕（先照[第 6 節](#6-完成通知webhook)定義 `MASTER_KEY` 與 `api`）：

```bash
api /team/block -d '{"team_id": "貼上TeamID"}'
```

```bash
api /team/unblock -d '{"team_id": "貼上TeamID"}'
```

結束合作時用 **Teams** → **…** → **Delete team**，有 webhook 的再移除：

```bash
scripts/webhook.sh remove initech
```

刪金鑰或 Team 不會刪掉已上傳的文件；它們到期才自動刪除。要提早刪，停用前用該金鑰呼叫 `DELETE /v1/documents/{id}`（見[文件 API](documents-api.md)）。

## 9. 查用量與紀錄

**Usage**：選時間區間（1），看請求總數與失敗數（2）；**Key Activity**（3）分金鑰看。本地模型沒有定價，花費永遠是 0。

![用量](../assets/admin/15-usage.png)

**Logs**：每筆請求的狀態（1）與金鑰名稱（2）；用 **Filters**（3）依 Team、金鑰或狀態篩選。紀錄保留 90 天，**不含影像、文字與辨識結果**。

![請求紀錄](../assets/admin/14-logs.png)

回報問題時，請呼叫端附回應標頭 `x-litellm-call-id` 與時間。失敗的狀態碼怎麼判讀，見[故障排除](troubleshooting.md#呼叫時的狀態碼)。

## 10. 日常維運

指令在伺服器的 `~/macos-ai-gateway` 執行，透過 SSH 時先 `security unlock-keychain`。

| 什麼時候 | 做什麼 | 指令 |
| :--- | :--- | :--- |
| 每天 | 服務是否都在、佇列是否塞住 | `scripts/service.sh status` |
| 每週 | 有沒有新備份（每天 03:30 自動做） | `ls -lt "$HOME/Library/Application Support/macos-ai-gateway/backups" \| head -3` |
| 改設定或異常後 | 每個引擎實際辨識一次 | `scripts/healthcheck.sh` |
| 有新版本 | 更新（服務會中斷，挑離峰） | `scripts/update.sh` |
| 需要時 | 立即備份 | `scripts/backup.sh` |

每一項的細節、自動更新、還原與換機，見[維運](operations.md)。日誌在 `~/Library/Logs/macos-ai-gateway/`，出問題照[故障排除](troubleshooting.md)查。

每季檢查一次：還在用的金鑰有沒有主人、離職管理員的帳號是否已刪（**Internal Users**）、salt key 是否另存在密碼管理器。
