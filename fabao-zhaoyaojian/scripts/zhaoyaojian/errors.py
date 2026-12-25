# -*- coding: utf-8 -*-
from enum import Enum
from .output import mask_connection

class ErrorCode(str, Enum):
    DDL_ERROR = "DDL_ERROR"
    QUERY_ERROR = "QUERY_ERROR"
    PACKAGE_MISSING = "PACKAGE_MISSING"
    CONNECTION_ERROR = "CONNECTION_ERROR"
    SQL_ERROR = "SQL_ERROR"
    KEY_EXISTS = "KEY_EXISTS"
    NOT_EXISTS = "NOT_EXISTS"
    INTERRUPTED = "INTERRUPTED"
    INTERNAL_ERROR = "INTERNAL_ERROR"

class ZhaoyaoError(Exception):
    """On error, give a hint to the LLM to retry"""
    def __init__(
        self, errmsg: str, hint: str | None = None,
        errcode: ErrorCode = ErrorCode.DDL_ERROR
    ) -> None:
        super().__init__(errmsg)
        self.errmsg_ = errmsg
        self.hint_ = hint
        self.errcode_ = errcode

    def to_dict(self) -> dict[str, str]:
        payload = {
            "error_code": self.errcode_, "message": mask_connection(self.errmsg_)
        }
        if self.hint_:
            payload["hint"] = mask_connection(self.hint_)
        return payload
