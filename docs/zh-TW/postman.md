# 用 Postman 呼叫

給要用 Postman 試這套 API 的人：匯入哪些檔案、怎麼設定，以及怎麼上傳一張圖並看懂結果。需要閘道的位址和一把金鑰；欄位的完整定義在 [API](api.md)。

## 匯入哪些檔案

集合一定要，環境檔依你在哪裡用選一份：

| 檔案 | 內容 | 什麼時候匯入 |
| :--- | :--- | :--- |
| [`macos-ai-gateway.postman_collection.json`](../postman/macos-ai-gateway.postman_collection.json) | 所有請求，附說明、檢查與範例回應 | 一定要 |
| [`server.postman_environment.json`](../postman/server.postman_environment.json) | 位址與金鑰的欄位，位址是範例 | 從其他機器連線 |
| [`local.postman_environment.json`](../postman/local.postman_environment.json) | 同上，位址是 `127.0.0.1` | Postman 就在伺服器上執行 |

只匯入環境檔不會有任何請求。

## 設定

1. 在 Postman 按 **Use resources or import**（v11 是側欄的 **Import**）→ **Import**，把集合與一份環境檔拖進去。沒有下載倉庫時，改貼這兩個網址，一次一個：

   ```text
   https://raw.githubusercontent.com/elihu0211/ai-gateway/main/docs/postman/macos-ai-gateway.postman_collection.json
   https://raw.githubusercontent.com/elihu0211/ai-gateway/main/docs/postman/server.postman_environment.json
   ```

2. 在右上角的環境選單選用剛匯入的環境。
3. 打開這個環境，填兩個值：

   | 變數 | 填什麼 |
   | :--- | :--- |
   | `gateway` | 閘道的位址，不加 `/v1`。用 `local` 時不用改 |
   | `api_key` | 你的金鑰。還沒有就請管理員建立，見[連線與金鑰](api.md#連線與金鑰) |

   不要按 **Share**，按了會把值同步到 Postman 的雲端；想加密保存就按 **Secure** 放進 Local Vault。VS Code 擴充功能分成兩欄，填 Current value，不要填 Initial value。

4. 送「0. 確認連線」的兩個請求。兩個都是 200，位址和金鑰就都對了。

之後匯入新版的集合，不會動到環境裡的位址與金鑰。

## 上傳一份檔案

1. 打開「2. 文件 API」的「1. 上傳」。
2. 在 **Body** 的 `file` 選檔：圖片或 PDF，格式見[文件 API](documents-api.md#2-上傳)。其他欄位不用填，辨識方式由服務決定。要表格與版面時勾選 `task`，填 `markdown`。
3. 按 **Send**，再送「2. 看進度」直到 `status` 是 `completed`（用 **Run folder** 會自動重問）。
4. 送「4. 取結果：document.v1」。文字在 `pages[].lines`，每行有 `text`、`bbox`（位置）、`confidence`（信心值）與 `review`（要不要人工核對）。

## 取回表單欄位

在「1. 上傳」勾選 `document_annotation_format`，把 `title` 改成表單上的標籤。結果在 document.v1 的 `document_annotation`，它是 JSON 字串，要再解析一次。`warnings` 列出找不到、型別不合或沒把握的欄位；沒有警告不代表一定正確，被印章蓋到的字尤其要人工核對。

Schema 的寫法與限制見[取回表單欄位](api.md#取回表單欄位)。

## 檢查漏蓋章

在「1. 上傳」勾選 `stamp_fields`，填表單上的標籤，用逗號分開。document.v1 的 `stamp_checks` 列出每一欄是有章、沒有章還是無法確定。只認紅章與藍章，見[規則與限制](api.md#檢查漏蓋章)。

## 分層

| 資料夾 | 子資料夾 | 用途與注意 |
| :--- | :--- | :--- |
| 0. 確認連線 | | 位址與金鑰對不對 |
| 1. OCR：Chat Completions | 讀文字、取欄位 | 用 OpenAI 相容的格式讀一張影像；不收 PDF |
| 2. 文件 API | 基本流程、分段續傳、清單 | 讀影像與 PDF；先送「1. 上傳」，`document_id` 會自動填入 |
| 3. 去識別化 | 單張影像（Chat）、整份文件（文件 API） | 把個資塗掉；重要的頁面要由人看過 |
| 4. 實際案例 | 每種單據一個 | 見[實際案例](#實際案例) |
| 5. 錯誤 | 認證與權限、請求內容、資源 | 本來就會得到 4xx |
| 6. 直連服務 | 健康狀態、去識別化（直連） | 除錯用，只能在伺服器本機 |

## 實際案例

每個子資料夾是一種單據的完整流程：上傳、等到做完、取結果。在「1. 上傳」的 **Body** 選表中的檔案（沒有下載倉庫時，從 GitHub 的 `samples/` 下載），再對子資料夾按 **Run folder**。範例回應是送給本機服務後抄下的，詞框省略。

| 案例 | 樣本 | 看什麼 |
| :--- | :--- | :--- |
| 電子發票 | `samples/einvoice.png` | `invoices`，值來自 QR Code |
| 三聯式統一發票 | `samples/triplicate.png` | 發票章裡的賣方、表頭的買受人、稅額 |
| 收據 | `samples/receipt.png` | 沒有字軌號碼時的 `invoices` |
| 表單取欄位 | `samples/form.png` | `document_annotation` |
| 漏蓋章檢查 | `samples/form.png` | `stamp_checks` |
| 個資表單去識別化 | `samples/form.png` | 下載塗好的檔案 |

範例資料都是虛構的。

## 送不出去或結果不對

| 看到 | 原因 | 怎麼辦 |
| :--- | :--- | :--- |
| 連不到 `127.0.0.1` | 選到 `local` 環境，但 Postman 不在伺服器上 | 改選 `server` 環境 |
| 網址裡還有 `{{gateway}}` | 沒有選用環境或集合不完整 | 在右上角選用環境 |
| 找不到 `ai.example.com` | `gateway` 還是範例位址 | 改成你的位址 |
| 401 | 金鑰沒填或不對 | 檢查目前環境的 `api_key` |
| 403 | 這把金鑰不能用這個模型，或只能走其他路徑 | Chat 請求改 `ocr_model`；上傳請管理員調整金鑰 |
| 404 | `gateway` 多加了 `/v1`，或該路徑沒有對外公開 | 去掉 `/v1` |
| 400，`document_annotation_format is not supported` | 伺服器版本比集合舊 | 請管理員[更新伺服器](operations.md#更新) |
| 找不到檔案 | `file` 還是範例路徑 | 在 **Body** 重新選檔 |

其他狀態碼見 [API 的錯誤說明](api.md#錯誤)。
