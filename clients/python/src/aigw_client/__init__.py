"""Client of the OCR interface of macos-ai-gateway."""
from aigw_client.ocr import (Char, Document, DocumentLine, GatewayError, InvalidResponse, Line, OcrClient, Page,
                             RateLimited, Reading, Redaction, Region, Rejected, Unauthorized, Unavailable, Untrusted)

__all__ = ["Char", "Document", "DocumentLine", "GatewayError", "InvalidResponse", "Line", "OcrClient", "Page",
           "RateLimited", "Reading", "Redaction", "Region", "Rejected", "Unauthorized", "Unavailable", "Untrusted"]
