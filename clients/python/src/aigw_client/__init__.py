"""macos-ai-gateway 的 OCR 介面用戶端。"""
from aigw_client.ocr import (Char, Document, DocumentLine, GatewayError, InvalidResponse, Line, OcrClient, Page,
                             RateLimited, Reading, Redaction, Region, Rejected, Unauthorized, Unavailable, Unread, Untrusted)

__all__ = ["Char", "Document", "DocumentLine", "GatewayError", "InvalidResponse", "Line", "OcrClient", "Page",
           "RateLimited", "Reading", "Redaction", "Region", "Rejected", "Unauthorized", "Unavailable", "Unread", "Untrusted"]
