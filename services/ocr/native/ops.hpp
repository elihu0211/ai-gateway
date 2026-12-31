// 編譯操作共用的東西：知道自身列長度的影像視圖，以及跨核心的迴圈。
#pragma once

#include <cstddef>
#include <cstdint>
#include <dispatch/dispatch.h>
#include <span>

#include "ocr_native.h"

namespace ocr {

extern const ocr_op kIllumination, kSkew, kUprightLines;

// ocr_native_run 檢查過的呼叫中的一張影像。每一列是 span，函式庫以強化的標準函式庫建置：超出列的索引會終止行程，而非繼
// 續讀下去。
class View {
 public:
  explicit View(const ocr_image& image) : image_(image) {}
  int32_t width() const { return image_.width; }
  int32_t height() const { return image_.height; }
  std::span<uint8_t> row(int32_t y) const {
    return {image_.data + static_cast<size_t>(y) * image_.stride,
            static_cast<size_t>(image_.width) * static_cast<size_t>(image_.channels)};
  }

 private:
  ocr_image image_;
};

// 在多個核心上執行 fn(0) 到 fn(count - 1)。fn 不得丟例外，因此也不得配置記憶體。
template <typename Fn>
void in_parallel(size_t count, const Fn& fn) {
  const Fn* body = &fn;
  dispatch_apply(count, DISPATCH_APPLY_AUTO, ^(size_t at) {
    (*body)(at);
  });
}

}  // namespace ocr
