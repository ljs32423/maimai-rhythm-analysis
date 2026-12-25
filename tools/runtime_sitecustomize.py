"""让隔离的嵌入式 Python 能导入发布包中的应用代码。

构建脚本将本文件复制为 site-packages/sitecustomize.py，解释器启用 site
后会自动加载。启动器通过 MRA_APP_ROOT 传入 app 目录，避免依赖系统 Python。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


# 仅当启动器显式设置应用目录时才干预搜索路径；开发环境保持系统默认行为。
configured = os.environ.get("MRA_APP_ROOT")
if configured:
    app_root = str(Path(configured).expanduser().resolve())
    # 放在搜索路径首位，优先加载当前发布包代码；重复加载时不重复插入。
    if app_root not in sys.path:
        sys.path.insert(0, app_root)
