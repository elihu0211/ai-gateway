// 以任意大小的影像呼叫每個影像運算，並以 sanitizer 建置：scripts/build-native.sh --check。
// 是獨立程式而不是 Python 中的函式庫：sanitizer 必須從一開始就存在，而為 hardened runtime 簽章的直譯器會丟掉載入它所需
// 的變數。
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <random>

#include "../services/ocr/native/ocr_native.h"

namespace {

std::mt19937 rng(0);
int whole(int from, int to) { return std::uniform_int_distribution<int>(from, to)(rng); }
float real(float from, float to) { return std::uniform_real_distribution<float>(from, to)(rng); }

// 恰好是影像需要的位元組數：最後一列以最後一個像素結束，多一個位元組就會被發現。
struct Image {
  std::unique_ptr<uint8_t[]> bytes;
  ocr_image view{};
  Image(int width, int height, int channels, int spare, float ink) {
    const size_t row = static_cast<size_t>(width) * static_cast<size_t>(channels), stride = row + static_cast<size_t>(spare);
    const size_t size = stride * static_cast<size_t>(height - 1) + row;
    bytes = std::make_unique<uint8_t[]>(size);
    for (size_t at = 0; at < size; ++at)
      bytes[at] = ink < 0 ? static_cast<uint8_t>(whole(0, 255)) : real(0, 1) < ink;
    view = {bytes.get(), stride, width, height, channels, 0};
  }
};

const ocr_op* find(const ocr_library* library, const char* name) {
  for (uint32_t at = 0; at < library->op_count; ++at)
    if (!std::strcmp(library->ops[at]->name, name)) return library->ops[at];
  std::fprintf(stderr, "no operation %s\n", name);
  std::exit(1);
}

int32_t run(const ocr_op* op, const ocr_image* in, const ocr_image* out, const void* params, void* items, uint64_t room) {
  ocr_call call{in, out, params, items, room, 0};
  const int32_t status = ocr_native_run(op, &call);
  if ((status != OCR_OK && status != OCR_NO_ROOM) || call.count > room) {
    std::fprintf(stderr, "%s: status %d, %llu items\n", op->name, status, static_cast<unsigned long long>(call.count));
    std::exit(1);
  }
  return status;
}

}  // namespace

int main() {
  const ocr_library* library = ocr_native_library(OCR_NATIVE_ABI);
  if (!library || library->op_count != 3) return std::fprintf(stderr, "add the new operation to this check\n"), 1;
  const ocr_op *light = find(library, "illumination"), *skew = find(library, "skew"), *lines = find(library, "upright_lines");
  for (int round = 0; round < 600; ++round) {
    const int width = whole(1, 90), height = whole(1, 90), spare = round % 2 ? whole(1, 9) : 0;
    const float inks[] = {0.02f, 0.3f, 1.0f};
    const Image page(width, height, 3, spare, -1), lit(width, height, 3, spare, -1), ink(width, height, 1, spare, inks[round % 3]);
    const Image background(whole(1, 20), whole(1, 20), 1, 0, -1);
    const ocr_image pair[] = {page.view, background.view};
    const ocr_illumination tone{real(1, 255)};
    run(light, pair, &lit.view, &tone, nullptr, 0);
    const ocr_skew limit{real(0.1f, 45)};
    const auto angle = std::make_unique<float[]>(1);
    run(skew, &ink.view, nullptr, &limit, angle.get(), 1);
    const ocr_upright_lines wanted{real(0.001f, 0.1f), real(0.01f, 0.5f), whole(1, 20), whole(1, 40), whole(0, 200)};
    const auto room = static_cast<size_t>(whole(1, 64));
    const auto found = std::make_unique<ocr_segment[]>(room);
    run(lines, &ink.view, nullptr, &wanted, found.get(), room);
  }
  std::puts("done");
}
