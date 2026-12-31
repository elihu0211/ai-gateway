/* OCR 服務（Python）與其編譯影像操作之間的邊界：雙方唯一都知道的標頭檔。
 *
 * 操作（"op"）是一個有名稱的像素迴圈。某頁是否需要它、順序與限制為何，都在 Python 端決定（services/ocr/src/pipeline）；
 * op 不做任何決定。新增方式：在本檔旁寫 <name>.cpp，於 ops.hpp 宣告，列入 library.cpp，並在 src/pipeline/native.py
 * 給它一個方法。
 *
 * Versions    函式庫與服務來自同一個 commit。build_id 是原始碼的 SHA-256，服務會拒絕原始碼與旁邊不符的函式庫。
 *             下列任一版面配置改變時提高 OCR_NATIVE_ABI；op 可能回傳與先前不同的位元時提高 op->version。
 * Memory      一切由呼叫端配置與釋放。op 回傳後不保留任何指標，也不寫入任何輸入。輸出不得與輸入重疊。
 * Threads     每個 op 可同時從多個執行緒呼叫。結果與執行緒數無關。
 * Errors      一個狀態碼，絕不丟例外，且不含任何關於頁面的資訊。錯誤後輸出未定義。
 * Trust       尺寸與像素來自陌生人的檔案，因此每次呼叫在 op 看到之前先在此檢查。
 *             op 是本 repository 的一部分；不從其他地方載入函式庫。 */
#ifndef OCR_NATIVE_H
#define OCR_NATIVE_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define OCR_NATIVE_ABI 1u

enum {
  OCR_OK = 0,
  OCR_BAD_CALL = 1, /* op 不接受的指標、尺寸、通道數或參數：呼叫端的錯誤 */
  OCR_NO_ROOM = 2,  /* 找到的項目多於呼叫端的空間 */
  OCR_NO_MEMORY = 3,
  OCR_FAILED = 4
};

typedef struct ocr_image {
  uint8_t *data;   /* 每通道 8 位元，通道並排 */
  uint64_t stride; /* 一列到下一列的位元組數，至少 width * channels */
  int32_t width, height;
  int32_t channels; /* 1，或 3 代表 RGB */
  uint32_t reserved;
} ocr_image;

typedef struct ocr_call {
  const ocr_image *in; /* 數量同 op->inputs */
  const ocr_image *out; /* 大小同 in[0]；不寫影像的 op 為 NULL */
  const void *params;
  void *items;       /* op 找到或量到的內容，每筆 op->item_size 位元組 */
  uint64_t capacity; /* 可容納的項目數 */
  uint64_t count;    /* 實際寫入的項目數，由 op 設定 */
} ocr_call;

typedef struct ocr_op {
  const char *name;
  uint32_t version;
  uint32_t inputs;         /* 1 或 2 */
  int32_t in_channels[2];
  int32_t out_channels;    /* 0：沒有輸出影像 */
  uint32_t params_size, item_size;
  uint32_t reserved;
  int32_t (*run)(ocr_call *call); /* 不可直接呼叫：ocr_native_run 會先檢查呼叫 */
} ocr_op;

typedef struct ocr_library {
  uint32_t abi;
  uint32_t op_count;
  const char *build_id;
  const ocr_op *const *ops;
} ocr_library;

/* 函式庫不支援此版本邊界時為 NULL。 */
__attribute__((visibility("default"))) const ocr_library *ocr_native_library(uint32_t abi);
__attribute__((visibility("default"))) int32_t ocr_native_run(const ocr_op *op, ocr_call *call);

/* "illumination"：in[0] RGB 頁面，in[1] 其背景（較小、單通道） -> 光線均勻的頁面 */
typedef struct ocr_illumination {
  float target; /* 背景獲得的色調 */
} ocr_illumination;

/* "skew"：in[0] 以非零像素表示墨跡 -> 一個 float，使其列水平的角度；沒有改善時為 0 */
typedef struct ocr_skew {
  float max_angle;
} ocr_skew;

/* "upright_lines"：in[0] 以非零像素表示記號 -> ocr_segment，沿影像向下的直線段 */
typedef struct ocr_upright_lines {
  float angle_step; /* 兩個方向之間的弧度 */
  float max_slant;  /* 橫向與縱向之比：線段可偏離垂直多遠 */
  int32_t votes;    /* 一條線上要有這麼多記號才追蹤 */
  int32_t min_length, max_gap; /* 像素 */
} ocr_upright_lines;
typedef struct ocr_segment {
  int32_t x0, y0, x1, y1;
} ocr_segment;

#ifdef __cplusplus
}
static_assert(sizeof(ocr_image) == 32 && sizeof(ocr_call) == 48 && sizeof(ocr_op) == 48 && sizeof(ocr_library) == 24);
#endif
#endif
