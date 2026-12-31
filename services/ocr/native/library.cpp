// 操作表，以及每次呼叫在執行任一操作前要通過的檢查。
#include <new>

#include "ops.hpp"

#ifndef OCR_BUILD_ID
#error "build this with scripts/build-native.sh"
#endif

namespace {

constexpr int32_t kLongest = 1 << 16;          // 每邊像素數
constexpr int64_t kLargest = INT64_C(1) << 28;  // 總像素數：可用 32 位元計數，並放得進記憶體

const ocr_op* const kOps[] = {&ocr::kIllumination, &ocr::kSkew, &ocr::kUprightLines};
const ocr_library kLibrary = {OCR_NATIVE_ABI, sizeof(kOps) / sizeof(kOps[0]), OCR_BUILD_ID, kOps};

bool usable(const ocr_image& image, int32_t channels) {
  return image.data && image.channels == channels && image.width > 0 && image.height > 0 && image.width <= kLongest &&
         image.height <= kLongest && static_cast<int64_t>(image.width) * image.height <= kLargest && image.stride >= static_cast<uint64_t>(image.width) * static_cast<uint64_t>(channels) &&
         image.stride <= UINT64_C(1) << 32;
}

bool overlap(const ocr_image& a, const ocr_image& b) {
  const auto start = [](const ocr_image& image) { return reinterpret_cast<uintptr_t>(image.data); };
  const auto end = [&](const ocr_image& image) { return start(image) + image.stride * static_cast<uint64_t>(image.height); };
  return start(a) < end(b) && start(b) < end(a);
}

bool fits(const ocr_op& op, const ocr_call& call) {
  if (!call.in || (op.params_size && !call.params) || (op.item_size && (!call.items || !call.capacity))) return false;
  for (uint32_t at = 0; at < op.inputs; ++at)
    if (!usable(call.in[at], op.in_channels[at])) return false;
  if (!op.out_channels) return true;
  if (!call.out || !usable(*call.out, op.out_channels)) return false;
  if (call.out->width != call.in[0].width || call.out->height != call.in[0].height) return false;
  for (uint32_t at = 0; at < op.inputs; ++at)
    if (overlap(*call.out, call.in[at])) return false;
  return true;
}

}  // namespace

extern "C" const ocr_library* ocr_native_library(uint32_t abi) { return abi == OCR_NATIVE_ABI ? &kLibrary : nullptr; }

extern "C" int32_t ocr_native_run(const ocr_op* op, ocr_call* call) {
  if (!op || !call) return OCR_BAD_CALL;
  call->count = 0;
  if (!fits(*op, *call)) return OCR_BAD_CALL;
  try {
    return op->run(call);
  } catch (const std::bad_alloc&) {
    return OCR_NO_MEMORY;
  } catch (...) {
    return OCR_FAILED;
  }
}
