// How far a page is turned: at the right angle its ink falls into the sharpest rows, or columns. Only the places of the
// ink are turned, not the page.
#include <algorithm>
#include <cmath>
#include <numbers>
#include <vector>

#include "ops.hpp"

namespace {

constexpr double kWorth = 1.1;  // rows this much sharper than on the page as it is, or it stays as it is
constexpr float kMostAngle = 45.0f;

struct Ink {
  std::vector<float> x, y;  // from the middle of the page
  size_t side;              // of a square that holds the page at any angle
};

double sharpness(std::span<const int32_t> counts) {
  double sum = 0.0;
  for (size_t at = 1; at < counts.size(); ++at) {
    const double step = static_cast<double>(counts[at] - counts[at - 1]);
    sum += step * step;
  }
  return sum;
}

// `counts` has room for the columns and the rows of the square, all of it zero.
double score(const Ink& ink, float degrees, std::span<int32_t> counts) {
  const double radians = static_cast<double>(degrees) * (std::numbers::pi / 180.0);
  const auto c = static_cast<float>(std::cos(radians)), s = static_cast<float>(std::sin(radians));
  const float half = static_cast<float>(ink.side) * 0.5f;
  const auto columns = counts.first(ink.side), rows = counts.subspan(ink.side, ink.side);
  const auto side = static_cast<int64_t>(ink.side);
  for (size_t at = 0; at < ink.x.size(); ++at) {
    const float x = ink.x[at], y = ink.y[at];
    // as cv2.getRotationMatrix2D turns a point by +degrees, with y running down
    const int64_t column = std::lround(x * c + y * s + half), row = std::lround(-x * s + y * c + half);
    if (column >= 0 && column < side) ++columns[static_cast<size_t>(column)];
    if (row >= 0 && row < side) ++rows[static_cast<size_t>(row)];
  }
  return std::max(sharpness(columns), sharpness(rows));
}

struct Best {
  float angle;
  double score;
};

Best best_of(const Ink& ink, const std::vector<float>& angles) {
  std::vector<double> scores(angles.size());
  std::vector<int32_t> counts(angles.size() * 2 * ink.side);
  ocr::in_parallel(angles.size(), [&](size_t at) {
    scores[at] = score(ink, angles[at], std::span(counts).subspan(at * 2 * ink.side, 2 * ink.side));
  });
  const auto best = std::max_element(scores.begin(), scores.end());
  return {angles[static_cast<size_t>(best - scores.begin())], *best};
}

int32_t run(ocr_call* call) {
  const ocr::View marks(call->in[0]);
  const float most = static_cast<const ocr_skew*>(call->params)->max_angle;
  if (!(most > 0.0f && most <= kMostAngle)) return OCR_BAD_CALL;
  float& found = *static_cast<float*>(call->items);
  found = 0.0f;
  call->count = 1;

  Ink ink;
  const float middle_x = static_cast<float>(marks.width()) * 0.5f, middle_y = static_cast<float>(marks.height()) * 0.5f;
  for (int32_t y = 0; y < marks.height(); ++y) {
    const auto row = marks.row(y);
    for (size_t x = 0; x < row.size(); ++x)
      if (row[x]) {
        ink.x.push_back(static_cast<float>(x) - middle_x);
        ink.y.push_back(static_cast<float>(y) - middle_y);
      }
  }
  if (ink.x.empty()) return OCR_OK;
  ink.side = static_cast<size_t>(std::hypot(static_cast<float>(marks.height()), static_cast<float>(marks.width()))) + 2;

  std::vector<float> angles;
  for (float angle = -most; angle < most + 0.5f; angle += 1.0f) angles.push_back(angle);
  const float near = best_of(ink, angles).angle;
  angles.clear();
  for (float angle = near - 0.8f; angle < near + 0.9f; angle += 0.2f) angles.push_back(angle);
  const Best best = best_of(ink, angles);
  if (best.score > kWorth * best_of(ink, {0.0f}).score) found = best.angle;
  return OCR_OK;
}

}  // namespace

const ocr_op ocr::kSkew = {"skew", 1, 1, {1, 0}, 0, sizeof(ocr_skew), sizeof(float), 0, run};
