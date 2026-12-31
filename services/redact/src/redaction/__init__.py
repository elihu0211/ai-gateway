"""找出頁面上的個資並塗掉：文字的偵測器，以及文字與非文字內容的框。"""
from redaction.detect import ENTITIES, Hit, RuleError, Ruleset, find, load as load_rules, luhn, valid_tw_id
from redaction.names import Looked, find_addresses, find_names
from redaction.paint import SizeMismatch, analyze, paint, redact, upright
from redaction.pdf import PdfRefused, is_pdf, merge, open_pages, page_pdf
from redaction.color import red_boxes
from redaction.inpaint import erase
from redaction.plan import (COLOR_KINDS, FILLS, REGION_KINDS, VISION_KINDS, VISUAL, Finding, NoVision, Options,
                            from_vision, is_fill, plan, refused, vision_boxes)

__all__ = ["COLOR_KINDS", "ENTITIES", "FILLS", "REGION_KINDS", "VISION_KINDS", "VISUAL", "Finding", "Hit", "Looked", "NoVision", "Options",
           "PdfRefused", "RuleError", "Ruleset", "SizeMismatch", "analyze", "erase", "find", "find_addresses", "find_names", "from_vision", "is_fill", "is_pdf", "luhn", "merge",
           "load_rules", "open_pages", "page_pdf", "paint", "plan", "red_boxes", "redact", "refused", "upright", "valid_tw_id", "vision_boxes"]
