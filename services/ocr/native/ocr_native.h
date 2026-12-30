/* The boundary between the OCR service (Python) and its compiled image operations: the only header both sides know.
 *
 * An operation ("op") is a pixel loop with a name. Whether a page needs it, in what order and with what limits is
 * decided in Python (services/ocr/src/pipeline); an op decides nothing. To add one: write <name>.cpp beside this file,
 * declare it in ops.hpp, list it in library.cpp, and give it a method in src/pipeline/native.py.
 *
 * Versions    Library and service come from the same commit. build_id is the SHA-256 of the sources, and the service
 *             refuses a library whose sources are not the ones beside it. OCR_NATIVE_ABI rises when a layout below
 *             changes; op->version rises when an op may return other bits than before.
 * Memory      The caller allocates and frees everything. No op keeps a pointer after it returns, and none writes to
 *             an input. An output may not overlap an input.
 * Threads     Every op may be called from several threads at once. The result never depends on their number.
 * Errors      A status, never an exception, and nothing about the page. After an error the outputs are undefined.
 * Trust       Sizes and pixels come from files of strangers, so every call is checked here before an op sees it.
 *             Ops are part of this repository; no library is loaded from anywhere else. */
#ifndef OCR_NATIVE_H
#define OCR_NATIVE_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define OCR_NATIVE_ABI 1u

enum {
  OCR_OK = 0,
  OCR_BAD_CALL = 1, /* a pointer, size, channel count or parameter the op does not take: a mistake of the caller */
  OCR_NO_ROOM = 2,  /* more items were found than the caller has room for */
  OCR_NO_MEMORY = 3,
  OCR_FAILED = 4
};

typedef struct ocr_image {
  uint8_t *data;   /* 8 bits a channel, channels side by side */
  uint64_t stride; /* bytes from one row to the next, at least width * channels */
  int32_t width, height;
  int32_t channels; /* 1, or 3 for RGB */
  uint32_t reserved;
} ocr_image;

typedef struct ocr_call {
  const ocr_image *in; /* as many as op->inputs */
  const ocr_image *out; /* as large as in[0], or NULL for an op that writes no image */
  const void *params;
  void *items;       /* what an op finds or measures, op->item_size bytes each */
  uint64_t capacity; /* items there is room for */
  uint64_t count;    /* items written, set by the op */
} ocr_call;

typedef struct ocr_op {
  const char *name;
  uint32_t version;
  uint32_t inputs;         /* 1 or 2 */
  int32_t in_channels[2];
  int32_t out_channels;    /* 0: no output image */
  uint32_t params_size, item_size;
  uint32_t reserved;
  int32_t (*run)(ocr_call *call); /* not to be called directly: ocr_native_run checks the call first */
} ocr_op;

typedef struct ocr_library {
  uint32_t abi;
  uint32_t op_count;
  const char *build_id;
  const ocr_op *const *ops;
} ocr_library;

/* NULL where the library does not speak this version of the boundary. */
__attribute__((visibility("default"))) const ocr_library *ocr_native_library(uint32_t abi);
__attribute__((visibility("default"))) int32_t ocr_native_run(const ocr_op *op, ocr_call *call);

/* "illumination": in[0] RGB page, in[1] its background, smaller, one channel -> the page lit evenly */
typedef struct ocr_illumination {
  float target; /* the tone the background gets */
} ocr_illumination;

/* "skew": in[0] ink as non-zero pixels -> one float, the degrees that turn its rows level; 0 where nothing is gained */
typedef struct ocr_skew {
  float max_angle;
} ocr_skew;

/* "upright_lines": in[0] marks as non-zero pixels -> ocr_segment, the straight pieces that run down the image */
typedef struct ocr_upright_lines {
  float angle_step; /* radians between two directions */
  float max_slant;  /* across per along: how far from upright a piece may run */
  int32_t votes;    /* marks in one line before it is followed */
  int32_t min_length, max_gap; /* pixels */
} ocr_upright_lines;
typedef struct ocr_segment {
  int32_t x0, y0, x1, y1;
} ocr_segment;

#ifdef __cplusplus
}
static_assert(sizeof(ocr_image) == 32 && sizeof(ocr_call) == 48 && sizeof(ocr_op) == 48 && sizeof(ocr_library) == 24);
#endif
#endif
