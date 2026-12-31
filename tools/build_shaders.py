"""使用 PySide6 自带的 qsb 构建桌面版着色器，运行界面时不需要编译工具。"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import PySide6


SHADERS = Path(__file__).resolve().parents[1] / "mra" / "desktop" / "qml" / "shaders"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="仅检查已提交的 .qsb 是否与源码一致")
    args = parser.parse_args()
    compiler = Path(PySide6.__file__).parent / ("qsb.exe" if os.name == "nt" else "qsb")
    if not compiler.is_file():
        parser.error(f"找不到 {compiler}，请安装开发环境的 PySide6")
    outdated = []
    with TemporaryDirectory() as temp:
        variants = [(src, src.with_suffix(".frag.qsb"), []) for src in sorted(SHADERS.glob("*.frag"))]
        for source, target, defines in variants:
            output = Path(temp) / target.name
            # Qt 6.11 的最新序列化格式不适用于所有受支持的 Qt 6.8+ 环境。
            subprocess.run([compiler, "--qt6", "--qsbversion", "65", *defines, "-o", output, source],
                           check=True, env=dict(os.environ, QT_HASH_SEED="0"))
            binary = output.read_bytes()
            if target.is_file() and target.read_bytes() == binary:
                continue
            if args.check:
                outdated.append(target.name)
            else:
                target.write_bytes(binary)
                print("已生成", target.name)
    if outdated:
        print("需重新生成", ", ".join(outdated))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
