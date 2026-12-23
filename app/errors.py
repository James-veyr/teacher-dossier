"""领域异常。"""

from __future__ import annotations


class MaterialHubError(Exception):
    """所有可向用户展示的领域错误的基类。"""


class ValidationError(MaterialHubError):
    pass


class NotFoundError(MaterialHubError):
    pass


class DuplicateError(MaterialHubError):
    def __init__(self, message: str, existing_id: int | None = None):
        super().__init__(message)
        self.existing_id = existing_id


class OwnershipError(MaterialHubError):
    pass


class RuleError(MaterialHubError):
    pass


class ExportError(MaterialHubError):
    pass


class ScannerError(MaterialHubError):
    pass


class AIError(MaterialHubError):
    def __init__(self, message: str, *, retryable: bool = False, code: str = "ai_error"):
        super().__init__(message)
        self.retryable = retryable
        self.code = code
