"""分階段 `pipeline.preprocess` 管線的單元測試。"""
from dataclasses import replace
import pathlib
import sys
import unittest

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src")]

from config import Preprocess  # noqa: E402
from pipeline.preprocess import (  # noqa: E402
    PageContext,
    prepare,
)

OPTIONS = Preprocess(
    max_side=4000,
    min_side=64,
    full_range=True,
    enlarge_below=12,
    enlarge_to=24,
    orientation=False,
    deskew=False,
    deskew_max_angle=10.0,
    illumination=True,
    border_trim=True,
)


class _CropTopTen:
    """移動頁面的階段。"""

    name = "crop_top_ten"

    def run(self, ctx: PageContext, options: Preprocess) -> PageContext:
        cropped = np.ascontiguousarray(ctx.image[10:, :])
        shift = np.array([[1.0, 0.0, 0.0], [0.0, 1.0, -10.0], [0.0, 0.0, 1.0]], dtype=np.float64)
        return ctx.updated(cropped, stage=self.name, homography=shift)


class PipelineTests(unittest.TestCase):
    def test_a_new_stage_needs_no_change_to_the_runner_to_compose_matrix_and_timing(self) -> None:
        page = np.full((200, 300, 3), 248, dtype=np.uint8)
        prepared = prepare(page, OPTIONS, stages=[_CropTopTen()])
        self.assertEqual(prepared.image.shape[:2], (190, 300))
        self.assertEqual(prepared.applied, ("crop_top_ten",))
        self.assertEqual(len(prepared.timings_ms), 1)
        self.assertEqual(prepared.timings_ms[0][0], "crop_top_ten")
        np.testing.assert_allclose(prepared.original_points(np.array([[0.0, 0.0]])), [[0.0, 10.0]], atol=1e-6)

    def test_chained_border_trim_preserves_inverse_mapping(self) -> None:
        bordered = np.full((300, 400, 3), 248, dtype=np.uint8)
        bordered[:20, :] = 10
        bordered[-20:, :] = 10
        bordered[:, :15] = 10
        bordered[:, -15:] = 10
        out = prepare(bordered, OPTIONS)
        self.assertIn("border_trim", out.applied)
        np.testing.assert_allclose(out.original_points(np.array([[0.0, 0.0]])), [[15.0, 20.0]], atol=1e-6)

    def test_smart_router_escalation_rules(self) -> None:
        import cv2
        from pipeline.router import should_escalate_to_vlm

        # 乾淨清晰、水平文字框的頁面 -> fast_ok
        clean = np.full((300, 400, 3), 255, dtype=np.uint8)
        for y in range(40, 260, 40):
            cv2.rectangle(clean, (40, y), (360, y + 10), (20, 20, 20), -1)
        esc, reason = should_escalate_to_vlm(clean, lines=[{"bbox": [40, 40, 360, 60], "confidence": 0.96}])
        self.assertEqual((esc, reason), (False, "fast_ok"))

        # 灰紙與橫過頁面的陰影不是浮水印
        grey = np.minimum(clean, 200).astype(np.uint8)
        shade = np.linspace(1.0, 0.6, clean.shape[1])[None, :, None]
        for page in (grey, (clean * shade).astype(np.uint8)):
            self.assertEqual(should_escalate_to_vlm(page), (False, "fast_ok"))

        # 模糊傳真 -> blurry_fax
        blur = cv2.GaussianBlur(clean, (11, 11), 3.5)
        esc_bl, reason_bl = should_escalate_to_vlm(blur)
        self.assertEqual((esc_bl, reason_bl), (True, "blurry_fax"))

        # 多數為直立框 -> vertical_layout
        vert_lines = [{"vertical": True, "confidence": 0.95}, {"vertical": True, "confidence": 0.95}]
        esc_v, reason_v = should_escalate_to_vlm(clean, lines=vert_lines)
        self.assertEqual((esc_v, reason_v), (True, "vertical_layout"))

        # 中位數高，但弱行（< 0.50）佔文字十分之一以上 -> low_line_confidence
        def read(*lines: tuple[float, int]) -> list[dict]:
            return [{"bbox": [40, 40 + 50 * at, 360, 60 + 50 * at], "confidence": confidence, "text": "字" * length}
                    for at, (confidence, length) in enumerate(lines)]

        self.assertEqual(should_escalate_to_vlm(clean, lines=read((0.367, 3), (0.976, 14), (0.999, 13))),
                         (True, "low_line_confidence"))
        # 文字頁上讀壞的頁碼或標誌仍走 fast 路徑
        self.assertEqual(should_escalate_to_vlm(clean, lines=read((0.049, 2), (0.976, 14), (0.999, 14))),
                         (False, "fast_ok"))
        # 0.50 以上的行不算弱，不論佔多少版面
        self.assertEqual(should_escalate_to_vlm(clean, lines=read((0.542, 20), (0.996, 20), (0.999, 20))),
                         (False, "fast_ok"))
        # 沒有弱行的低中位數也一樣：模型讀這類頁面並不比 pp-ocr 好
        self.assertEqual(should_escalate_to_vlm(clean, lines=read((0.62, 20), (0.71, 20), (0.97, 20))),
                         (False, "fast_ok"))

    def test_prepare_with_base_skips_non_deskew_stages(self) -> None:
        page = np.full((300, 400, 3), 248, dtype=np.uint8)
        deskew_opts = replace(OPTIONS, deskew=True)
        first = prepare(page, deskew_opts)
        self.assertIsNotNone(first.base)
        second = prepare(page, deskew_opts, enlarge=2.0, angle=5.0, _base=first.base)
        self.assertEqual([name for name, _ in second.timings_ms], ["deskew"])
        self.assertAlmostEqual(second.angle, 5.0, places=4)
        self.assertGreater(second.image.shape[0], 600)


if __name__ == "__main__":
    unittest.main()
