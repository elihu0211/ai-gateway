// 攤平頁面的光線：每個像素乘上能把周圍背景拉到單一色調的係數。背景以小圖傳入，途中放大，因此不需要整頁的浮點副本。
#include <algorithm>
#include <cmath>
#include <vector>

#include "ops.hpp"

namespace {

constexpr float kDarkest = 16.0f;  // 更暗的背景會把雜訊放大到全強度

struct Between {  // 像素落在小圖的哪兩個位置之間，以及離第二個有多近
  int32_t first, second;
  float share;
};

// `size` 中的像素 `at` 在有 `small` 個像素的邊上的位置，與 cv2.resize 的 INTER_LINEAR 放置方式相同。
Between between(int32_t at, int32_t size, int32_t small) {
  const float scale = static_cast<float>(small) / static_cast<float>(size);
  const float place = std::clamp((static_cast<float>(at) + 0.5f) * scale - 0.5f, 0.0f, static_cast<float>(small - 1));
  const auto first = static_cast<int32_t>(std::floor(place));
  return {first, std::min(first + 1, small - 1), place - static_cast<float>(first)};
}

uint8_t lit(uint8_t value, float gain) {
  return static_cast<uint8_t>(std::min(255.0f, std::max(0.0f, static_cast<float>(value) * gain + 0.5f)));
}

int32_t run(ocr_call* call) {
  const ocr::View page(call->in[0]), light(call->in[1]), out(*call->out);
  const float target = static_cast<const ocr_illumination*>(call->params)->target;
  if (!(target > 0.0f && target <= 255.0f)) return OCR_BAD_CALL;

  std::vector<Between> columns(static_cast<size_t>(page.width()));
  for (int32_t x = 0; x < page.width(); ++x) columns[static_cast<size_t>(x)] = between(x, page.width(), light.width());

  ocr::in_parallel(static_cast<size_t>(page.height()), [&](size_t at) {
    const auto y = static_cast<int32_t>(at);
    const Between row = between(y, page.height(), light.height());
    const auto above = light.row(row.first), below = light.row(row.second);
    const auto from = page.row(y), to = out.row(y);
    const float lower = row.share, upper = 1.0f - lower;
    for (size_t x = 0; x < columns.size(); ++x) {
      const Between& column = columns[x];
      const auto a = static_cast<size_t>(column.first), b = static_cast<size_t>(column.second);
      const float right = column.share, left = 1.0f - right;
      const float top = static_cast<float>(above[a]) * left + static_cast<float>(above[b]) * right;
      const float bottom = static_cast<float>(below[a]) * left + static_cast<float>(below[b]) * right;
      const float gain = target / std::max(kDarkest, top * upper + bottom * lower);
      for (size_t channel = 3 * x; channel < 3 * x + 3; ++channel) to[channel] = lit(from[channel], gain);
    }
  });
  return OCR_OK;
}

}  // namespace

const ocr_op ocr::kIllumination = {"illumination", 1, 2, {3, 1}, 3, sizeof(ocr_illumination), 0, 0, run};
