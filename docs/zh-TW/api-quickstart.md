# API 使用說明

用這組 API 可以讀出影像與 PDF 裡的文字，或把上面的個資塗掉。

## API 總表

| 功能 | 方法 | 路徑 |
| :--- | :--- | :--- |
| 讀取影像或短文件 | `POST` | `/v1/ocr` |
| 上傳長文件 | `POST` | `/v1/documents` |
| 查進度 | `GET` | `/v1/documents/{文件編號}` |
| 取結果 | `GET` | `/v1/documents/{文件編號}/result` |
| 塗掉個資 | `POST` | `/v1/chat/completions` |

所有路徑都接在服務位址後面，都需要金鑰。

## 開始之前

| 項目 | 內容 |
| :--- | :--- |
| 服務位址 | `https://ai.example.com` |
| 金鑰 | 向管理者取得，遺失重新申請 |

每個請求都要帶上金鑰：`Authorization: Bearer <金鑰>`。下面的指令用 `$API_KEY` 代表你的金鑰。金鑰只放在你的伺服器，不要放進網頁或手機 App。

## 讀取影像或短文件

適用 5 頁以內，送出後直接拿到結果。

```bash
curl https://ai.example.com/v1/ocr -H "Authorization: Bearer $API_KEY" -F model=hybrid-ocr -F file=@form.png
```

回應裡每一頁的文字在 `markdown`：

```json
{"pages": [{"index": 0, "markdown": "讀到的文字"}]}
```

可上傳 PNG、JPEG、TIFF、WebP、BMP、HEIC 或 PDF。

## 讀取長文件

超過 5 頁時分三步：上傳、查進度、取結果。最多 200 頁、50 MB。這項功能要先請管理者開通。

**1. 上傳**，回應裡的 `id` 是這份文件的編號：

```bash
curl https://ai.example.com/v1/documents -H "Authorization: Bearer $API_KEY" -F model=hybrid-ocr -F file=@scan.pdf
```

**2. 查進度**，`status` 變成 `completed` 就是讀完了，`failed` 表示失敗：

```bash
curl https://ai.example.com/v1/documents/文件編號 -H "Authorization: Bearer $API_KEY"
```

**3. 取結果**：

```bash
curl "https://ai.example.com/v1/documents/文件編號/result?format=text" -H "Authorization: Bearer $API_KEY"
```

結果只保留 24 小時，需要的話請自行存檔。

## 塗掉個資

把影像或 PDF（最多 20 頁）轉成 base64 後送出：

```text
POST https://ai.example.com/v1/chat/completions
```

```json
{
  "model": "redact",
  "messages": [{"role": "user", "content": [
    {"type": "image_url", "image_url": {"url": "data:image/png;base64,檔案內容"}}
  ]}]
}
```

PDF 把開頭換成 `data:application/pdf;base64,`。塗好的檔案在回應的 `choices[0].message.content` 裡。

系統可能漏掉個資，重要文件請人工看過。

## 發生錯誤時

| 狀態碼 | 意思 | 怎麼做 |
| :--- | :--- | :--- |
| 400、413、415、422 | 檔案或欄位有問題 | 修正後再送 |
| 401 | 金鑰錯誤或停用 | 向管理者重新申請 |
| 403、404 | 沒有權限，或找不到資料 | 向管理者確認 |
| 429 | 送得太頻繁 | 等一下再送 |
| 500、502、503 | 服務暫時有問題 | 稍後再試，持續發生請聯絡管理者 |

回報問題時，請附上發生時間、狀態碼與回應標頭裡的 `x-request-id`，不要附檔案內容或金鑰。

## 使用上限

| 項目 | 上限 |
| :--- | :--- |
| 單次上傳檔案 | 約 24 MB（長文件 50 MB） |
| 短文件頁數 | 5 頁 |
| 長文件頁數 | 200 頁 |
| 塗個資的 PDF | 20 頁 |
| 等待時間 | 建議設 10 分鐘 |

實際上限以管理者提供的為準。
