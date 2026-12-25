"""文件保存时的短暂文件占用重试。"""
from __future__ import annotations

import errno
import time
from typing import Callable, TypeVar


_T = TypeVar("_T")


def is_retryable_file_error(exc: OSError) -> bool:
    # Windows：拒绝访问、共享冲突、锁定冲突。索引器也可能短暂持有文件。
    return (getattr(exc, "winerror", None) in {5, 32, 33}
            or exc.errno in {errno.EACCES, errno.EBUSY, errno.EPERM})


def retry_file_operation(operation: Callable[[], _T]) -> _T:
    """仅重试可能由占用引起的错误，耗尽时保留原异常。"""
    delays = (0.05, 0.1, 0.2, 0.4, 0.8)
    for attempt in range(len(delays) + 1):
        try:
            return operation()
        except OSError as exc:
            if attempt == len(delays) or not is_retryable_file_error(exc):
                raise
            time.sleep(delays[attempt])
