// 影像記號中沿垂直向下的直線段：漸進式機率 Hough 轉換（Matas, Galambos and Kittler, 2000），只針對接近垂直的方向。
// cv2.HoughLinesP 會看所有方向且無法叫它不要；這裡所有方向的計數器可放進第二層快取，每個記號只計 25 個方向，而非 720 個。
#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <vector>

#include "ops.hpp"

namespace {

constexpr int kFraction = 16;  // 追蹤線段時，欄位置小數點後的位元數
constexpr float kMostSlant = 0.5f;  // 以及兩個方向之間的最大間距

// 乘法進位（multiply with carry）。每次起始方式相同，因此同一頁永遠得到相同的線。
class Dice {
 public:
  uint32_t below(uint32_t count) {
    state_ = static_cast<uint64_t>(static_cast<uint32_t>(state_)) * 4164903690u + (state_ >> 32);
    return static_cast<uint32_t>(state_) % count;
  }

 private:
  uint64_t state_ = ~UINT64_C(0);
};

struct Place {
  int32_t x, y;
};

// 對每個方向，計算該方向每條線上的記號數。
class Votes {
 public:
  Votes(int32_t width, int32_t height, const ocr_upright_lines& wanted) {
    const int32_t half = static_cast<int32_t>(std::atan(wanted.max_slant) / wanted.angle_step) + 1;
    for (int32_t at = -half; at <= half; ++at) {
      const double angle = static_cast<double>(at) * static_cast<double>(wanted.angle_step);
      across_.push_back(static_cast<float>(std::cos(angle)));
      down_.push_back(static_cast<float>(std::sin(angle)));
    }
    // x cos + y sin 介於 -height sin 與 width + height sin 之間
    before_ = static_cast<int32_t>(std::ceil(static_cast<float>(height) * down_.back())) + 1;
    lines_ = static_cast<size_t>(width) + 2 * static_cast<size_t>(before_) + 1;
    counts_.resize(across_.size() * lines_);
  }

  // 加入一個記號 -> 其所在線最多記號的方向，以及數量。
  std::pair<size_t, int32_t> add(Place mark) {
    size_t direction = 0;
    int32_t most = 0;
    for (size_t at = 0; at < across_.size(); ++at) {
      const int32_t count = ++of(mark, at);
      if (count > most) most = count, direction = at;
    }
    return {direction, most};
  }

  void remove(Place mark) {
    for (size_t at = 0; at < across_.size(); ++at) --of(mark, at);
  }

  // 此方向的線每往下一列移動的欄數。
  double slant(size_t direction) const {
    return -static_cast<double>(down_[direction]) / static_cast<double>(across_[direction]);
  }

 private:
  int32_t& of(Place mark, size_t direction) {
    const float line = static_cast<float>(mark.x) * across_[direction] + static_cast<float>(mark.y) * down_[direction];
    return std::span(counts_)[direction * lines_ + static_cast<size_t>(std::lrint(line) + before_)];
  }

  std::vector<float> across_, down_;
  std::vector<int32_t> counts_;
  int32_t before_ = 0;
  size_t lines_ = 0;
};

class Marks {
 public:
  explicit Marks(const ocr::View& image)
      : width_(image.width()), height_(image.height()), left_(static_cast<size_t>(width_) * static_cast<size_t>(height_)) {
    for (int32_t y = 0; y < height_; ++y) {
      const auto row = image.row(y);
      for (int32_t x = 0; x < width_; ++x)
        if (row[static_cast<size_t>(x)]) {
          places.push_back({x, y});
          at({x, y}) = 1;
        }
    }
  }

  uint8_t& at(Place place) {
    return std::span(left_)[static_cast<size_t>(place.y) * static_cast<size_t>(width_) + static_cast<size_t>(place.x)];
  }

  // 沿著線逐列呼叫 visit(place)，直到它回傳否或影像結束。
  template <typename Visit>
  void follow(Place from, double slant, int32_t way, const Visit& visit) const {
    const auto step = std::llround(slant * (1 << kFraction)) * way;
    int64_t column = (static_cast<int64_t>(from.x) << kFraction) + (1 << (kFraction - 1));
    for (int32_t y = from.y; y >= 0 && y < height_; y += way, column += step) {
      const auto x = static_cast<int32_t>(column >> kFraction);
      if (x < 0 || x >= width_ || !visit(Place{x, y})) return;
    }
  }

  std::vector<Place> places;

 private:
  int32_t width_, height_;
  std::vector<uint8_t> left_;  // 每個尚未屬於任何線的記號為 1
};

int32_t run(ocr_call* call) {
  const auto& wanted = *static_cast<const ocr_upright_lines*>(call->params);
  if (!(wanted.angle_step >= 1e-3f && wanted.angle_step <= kMostSlant && wanted.max_slant > 0.0f && wanted.max_slant <= kMostSlant) || wanted.votes < 1 ||
      wanted.min_length < 1 || wanted.max_gap < 0)
    return OCR_BAD_CALL;
  const std::span found(static_cast<ocr_segment*>(call->items), call->capacity);

  Marks marks(ocr::View(call->in[0]));
  Votes votes(call->in[0].width, call->in[0].height, wanted);
  Dice dice;
  auto& places = marks.places;
  while (!places.empty()) {
    std::swap(places[dice.below(static_cast<uint32_t>(places.size()))], places.back());
    const Place mark = places.back();
    places.pop_back();
    if (!marks.at(mark)) continue;  // 它已隨先前找到的線一併取走
    const auto [direction, count] = votes.add(mark);
    if (count < wanted.votes) continue;

    // 從此記號向兩方向，跨越間隙，直到線的最後一個記號
    const double slant = votes.slant(direction);
    Place ends[2] = {mark, mark};
    for (const int32_t way : {1, -1}) {
      Place& end = ends[way < 0];
      marks.follow(mark, slant, way, [&](Place place) {
        if (marks.at(place)) end = place;
        return std::abs(place.y - end.y) <= wanted.max_gap;
      });
    }
    const bool long_enough = ends[0].y - ends[1].y >= wanted.min_length;
    // 它的記號已處理完畢；太短的線段的記號仍計入它穿過的線
    for (const int32_t way : {1, -1})
      marks.follow(mark, slant, way, [&](Place place) {
        if (marks.at(place)) {
          marks.at(place) = 0;
          if (long_enough) votes.remove(place);
        }
        return place.y != ends[way < 0].y;
      });
    if (!long_enough) continue;
    if (call->count == found.size()) return OCR_NO_ROOM;
    found[call->count++] = {ends[1].x, ends[1].y, ends[0].x, ends[0].y};
  }
  return OCR_OK;
}

}  // namespace

const ocr_op ocr::kUprightLines = {"upright_lines", 1, 1, {1, 0}, 0, sizeof(ocr_upright_lines), sizeof(ocr_segment), 0, run};
