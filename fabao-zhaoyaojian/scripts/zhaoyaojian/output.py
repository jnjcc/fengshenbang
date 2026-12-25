# -*- coding: utf-8 -*-
"""Output contract with LLM"""
from typing import List, Any
from enum import Enum
import json
import re

class OutputFormat(str, Enum):
    JSON = "json"
    MARKDOWN = "md"

    @classmethod
    def choices(cls) -> List[str]:
        return [member.value for member in cls]

def markdown_escape(text: Any) -> Any:
    if isinstance(text, str):
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        text = text.replace("\n", "<br>")
        text = text.replace("|", "\\|")
    return text

def markdown_cell(value: Any) -> str:
    """One query result value as a Markdown table cell; SQL NULL is `NULL`,
    so it differs from the string 'None'"""
    if value is None:
        return "NULL"
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "0x" + bytes(value).hex()
    return markdown_escape(str(value))

def mask_connection(connection: str) -> str:
    """Mask the password of every DSN in `connection`; the userinfo runs to
    the last `@` of the netloc, so an unencoded `@` in a password is covered"""
    if connection.startswith("env:"):
        return connection
    return re.sub(r"(://[^:/@\s]+):[^/\s]*@", r"\1:***@", connection)

def has_password(connection: str) -> bool:
    return mask_connection(connection) != connection

def json_dumps(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, default=str)

class JsonOutput:
    @classmethod
    def success(cls, payload: dict[str, Any]) -> str:
        output: dict[str, Any] = {"ok": True}
        output.update(payload)
        return json_dumps(output)

    @classmethod
    def failure(cls, payload: dict[str, Any]) -> str:
        output: dict[str, Any] = {"ok": False}
        output.update(payload)
        return json_dumps(output)
