// Flattens the light on a page: every pixel is multiplied by what brings the background around it to one tone. The
// background comes small and is scaled up on the way, so that no copy of the page in floating point is needed.
#include <algorithm>
#include <cmath>
#include <vector>

#include "ops.hpp"

namespace {

constexpr float kDarkest = 16.0f;  // a darker background would raise noise to full strength

struct Between {  // the two places of the small image a pixel lies between, and how near it is to the second
  int32_t first, second;
  float share;
};

// Where pixel `at` of `size` lies on a side of `small` pixels, as cv2.resize places it for INTER_LINEAR.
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
