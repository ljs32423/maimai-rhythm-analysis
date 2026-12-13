#!/usr/bin/env python3
"""本地 Web 应用的便捷入口，行为与 ``python -m mra.web_app`` 一致。

本文件只是让用户能在仓库根目录直接以 ``python web_app.py`` 启动的薄壳，
不包含任何业务逻辑：配置读取、路由创建、Uvicorn 启动、实例复用与浏览器
唤起等全部实现在 mra.web_app 中（见 mra.web_app.main）。

命令行参数与 mra.web_app.main 一致：--host / --port / --no-browser；
进程退出码约定（0/2/3）同样沿用 mra.web_app.main。
"""
# 唯一的转交点：main() 解析参数并返回退出码，供下方脚本入口透传给操作系统
from mra.web_app import main


if __name__ == "__main__":
    # 把 main() 的退出码直接作为进程退出码（0/2/3），与 python -m mra.web_app 行为一致
    raise SystemExit(main())
