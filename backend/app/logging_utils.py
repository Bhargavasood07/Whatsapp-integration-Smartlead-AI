import logging
import re

# Patterns to mask PII before writing to application logs
_PHONE_RE = re.compile(r"(?<!\w)(?:\+?\d[\d\s\-()]{7,}\d)(?!\w)")
_EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
_PIN_RE = re.compile(r"\b[1-9]\d{5}\b")


def mask_pii(text: str) -> str:
    if not text:
        return text
    masked = _EMAIL_RE.sub("[EMAIL]", text)
    masked = _PHONE_RE.sub("[PHONE]", masked)
    masked = _PIN_RE.sub("[PIN]", masked)
    return masked


class PIIMaskingFilter(logging.Filter):
    """Redacts phone numbers, emails, and 6-digit PIN codes from log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
            record.msg = mask_pii(msg)
            record.args = None
        except Exception:
            pass
        return True


def configure_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    if not root.handlers:
        handler = logging.StreamHandler()
        formatter = logging.Formatter(
            "%(asctime)s | %(levelname)s | %(name)s | %(message)s"
        )
        handler.setFormatter(formatter)
        root.addHandler(handler)
    pii_filter = PIIMaskingFilter()
    for handler in root.handlers:
        if not any(isinstance(f, PIIMaskingFilter) for f in handler.filters):
            handler.addFilter(pii_filter)
