"""Presentation only. Never use these labels as supply, flow or BOM keys."""
import re


_MAKER = re.compile(r"^\s*旧\s*ERP\s*厂家编码\s*·\s*", re.I)
_MODEL = r"旧\s*ERP\s*型号\s*ID\s*·\s*"
_MODEL_PREFIX = re.compile(r"^\s*" + _MODEL + r"[^·]*(?:·\s*)?", re.I)
_MODEL_SUFFIX = re.compile(r"\s*·\s*" + _MODEL + r"[^·]*$", re.I)
_BOM = re.compile(r"^\s*旧\s*ERP\s*(?=BOM（按母件）|接收修订\s)", re.I)


def display_label(value):
    """Remove the generated prefix or model ID, retaining real names and punctuation."""
    if not isinstance(value, str) or "旧" not in value:
        return value
    value = _MAKER.sub("", value)
    value = _MODEL_PREFIX.sub("", value)
    value = _MODEL_SUFFIX.sub("", value)
    return _BOM.sub("", value)


def display_model(name, code="", model_id=""):
    """A real model may be numeric. Suppress only the fallback to its internal ID."""
    name = display_label(name)
    if name is not None and str(name).strip():
        return str(name)
    code = display_label(code)
    return "" if code is None or str(code) == str(model_id) else str(code)
