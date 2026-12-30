// What the compiled operations share: a view of an image whose rows know their length, and a loop over the cores.
#pragma once

#include <cstddef>
#include <cstdint>
#include <dispatch/dispatch.h>
#include <span>

#include "ocr_native.h"

namespace ocr {

extern const ocr_op kIllumination, kSkew, kUprightLines;

// An image of a call that ocr_native_run has checked. A row is a span, and the library is built with the hardened
// standard library: an index beyond the row ends the process instead of reading on.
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

// fn(0) to fn(count - 1), on several cores. fn may not throw, so it may not allocate.
template <typename Fn>
void in_parallel(size_t count, const Fn& fn) {
  const Fn* body = &fn;
  dispatch_apply(count, DISPATCH_APPLY_AUTO, ^(size_t at) {
    (*body)(at);
  });
}

}  // namespace ocr
