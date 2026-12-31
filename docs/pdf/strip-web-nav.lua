--[[ strip-web-nav：PDF 輸出時移除 GitHub 網頁用的語言切換列（English · 繁體中文）。
來源 docs/zh-TW/*.md 原樣保留，不影響網頁瀏覽。 ]]

if not quarto.doc.is_format("latex") then
  return {}
end

return {
  {
    Para = function(el)
      local txt = pandoc.utils.stringify(el)
      if txt == "English · 繁體中文" or txt == "English · 中文" then
        return {}
      end
      return nil
    end,
  },
}
