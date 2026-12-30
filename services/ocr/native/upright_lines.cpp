// The straight pieces that run down an image of marks: the progressive probabilistic Hough transform (Matas, Galambos
// and Kittler, 2000), for directions near upright alone. cv2.HoughLinesP looks in every direction and cannot be told
// not to; here the counters of all directions fit the second-level cache, and a mark is counted for 25 directions
// instead of 720.
#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <vector>

#include "ops.hpp"

namespace {

constexpr int kFraction = 16;  // bits behind the point of a column while a line is followed
constexpr float kMostSlant = 0.5f;  // and the widest step between two directions

// Multiply with carry. It starts the same way every time, so that a page always gives the same lines.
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

// Counts, for every direction, the marks on each line of that direction.
class Votes {
 public:
  Votes(int32_t width, int32_t height, const ocr_upright_lines& wanted) {
    const int32_t half = static_cast<int32_t>(std::atan(wanted.max_slant) / wanted.angle_step) + 1;
    for (int32_t at = -half; at <= half; ++at) {
      const double angle = static_cast<double>(at) * static_cast<double>(wanted.angle_step);
      across_.push_back(static_cast<float>(std::cos(angle)));
      down_.push_back(static_cast<float>(std::sin(angle)));
    }
    // x cos + y sin lies between -height sin and width + height sin
    before_ = static_cast<int32_t>(std::ceil(static_cast<float>(height) * down_.back())) + 1;
    lines_ = static_cast<size_t>(width) + 2 * static_cast<size_t>(before_) + 1;
    counts_.resize(across_.size() * lines_);
  }

  // Adds a mark -> the direction in which its line has the most, and how many.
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

  // Columns a line of this direction moves with every row down.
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

  // Calls visit(place) for one row after the other along a line, until it says no or the image ends.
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
  std::vector<uint8_t> left_;  // 1 for every mark that belongs to no line yet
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
    if (!marks.at(mark)) continue;  // it went with a line that was found before
    const auto [direction, count] = votes.add(mark);
    if (count < wanted.votes) continue;

    // from this mark both ways, over gaps, to the last mark of the line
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
    // its marks are done with; those of a piece that is too short still count for the lines they cross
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
