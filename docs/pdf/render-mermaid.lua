--[[ render-mermaid：PDF 輸出時將 GitHub Markdown 的 ```mermaid 程式碼區塊轉成向量 PDF（透過 mmdc）。
來源 docs/zh-TW/*.md 原樣保留，不影響 GitHub 網頁版。
以內容雜湊快取在 docs/.mermaid-cache/，避免重複啟動瀏覽器。 ]]

if not quarto.doc.is_format("latex") then
  return {}
end

local function ensure_dir(path)
  pandoc.system.make_directory(path, true)
end

local function cache_dir()
  local root = quarto.project.directory or "."
  return pandoc.path.join({ root, ".mermaid-cache" })
end

local function file_exists(path)
  local f = io.open(path, "rb")
  if f then
    f:close()
    return true
  end
  return false
end

local function render_mermaid(el)
  if not el.classes:includes("mermaid") then
    return nil
  end
  local dir = cache_dir()
  ensure_dir(dir)
  local hash = pandoc.utils.sha1(el.text)
  local mmd = pandoc.path.join({ dir, hash .. ".mmd" })
  local out = pandoc.path.join({ dir, hash .. ".pdf" })

  if not file_exists(out) then
    local f = assert(io.open(mmd, "w"))
    f:write(el.text)
    f:close()
    local cmd = string.format(
      'mmdc -i %q -o %q -t neutral -q',
      mmd,
      out
    )
    local ok, why, code = os.execute(cmd)
    if not ok or code ~= 0 or not file_exists(out) then
      error(string.format("render-mermaid: mmdc failed (%s %s) for %s", tostring(why), tostring(code), mmd))
    end
  end

  local rel_out = "../.mermaid-cache/" .. hash .. ".pdf"
  local img = pandoc.Image({}, rel_out, "", { width = "92%" })
  return pandoc.Para({ img })
end

return {
  {
    CodeBlock = render_mermaid,
  },
}
