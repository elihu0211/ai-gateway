--[[ strip-web-nav：PDF 輸出專用清理。
1. 移除 GitHub 網頁用的語言切換列（English · 繁體中文）。
2. 移除對外 API PDF 中關於「金鑰會過期／90 天到期」的敘述
   （不影響 /v1/documents 暫存檔留存說明，也不改動網頁版 .md）。 ]]

if not quarto.doc.is_format("latex") then
  return {}
end

local EXACT_STR = {
  ["上限與到期日"] = "速率上限",
  ["可限定模型、預算、速率與到期日"] = "可限定模型、預算與速率",
  ["金鑰打錯、過期或被停用"] = "金鑰打錯或被停用",
  ["金鑰無效、停用、過期；"] = "金鑰無效或停用；",
  ["沒有金鑰、金鑰無效、停用或過期"] = "沒有金鑰、金鑰無效或停用",
}

local function clean_inlines(inlines)
  local full = pandoc.utils.stringify(inlines)
  -- 移除「、90 天」
  if full == "每分鐘 60 次、90 天" then
    return pandoc.Inlines({ pandoc.Str("每分鐘"), pandoc.Space(), pandoc.Str("60"), pandoc.Space(), pandoc.Str("次") })
  end
  -- 移除「訊息有 `Expired` 或 `blocked` 就找管理員」裡的 `Expired` 與多餘「或」
  if full:find("Expired") and full:find("blocked") then
    local out = pandoc.Inlines({})
    for _, inl in ipairs(inlines) do
      if inl.t == "Code" and inl.text == "Expired" then
        -- drop
      elseif inl.t == "Str" and inl.text == "或" then
        -- drop
      else
        out:insert(inl)
      end
    end
    return out
  end
  -- 逐個 Str 做精確字串替換
  local changed = false
  local out = pandoc.Inlines({})
  for _, inl in ipairs(inlines) do
    if inl.t == "Str" then
      local s = inl.text
      for k, v in pairs(EXACT_STR) do
        local pat = k:gsub("([%^%$%(%)%%%.%[%]%*%+%-%?])", "%%%1")
        local replaced = s:gsub(pat, v)
        if replaced ~= s then
          s = replaced
          changed = true
        end
      end
      out:insert(pandoc.Str(s))
    else
      out:insert(inl)
    end
  end
  return changed and out or nil
end

return {
  {
    Para = function(el)
      local txt = pandoc.utils.stringify(el)
      if txt == "English · 繁體中文" or txt == "English · 中文" then
        return {}
      end
      if txt:find("^給剛拿到一把 API 金鑰的人") then
        return pandoc.Para({ pandoc.Str("取得 API 金鑰後，依本節完成首次呼叫、端點與模型選用、錯誤處理及金鑰管理。") })
      end
      local cleaned = clean_inlines(el.content)
      if cleaned then
        el.content = cleaned
        return el
      end
      return nil
    end,
    Plain = function(el)
      local cleaned = clean_inlines(el.content)
      if cleaned then
        el.content = cleaned
        return el
      end
      return nil
    end,
  },
}
