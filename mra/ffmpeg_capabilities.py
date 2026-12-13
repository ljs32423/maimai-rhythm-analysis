"""统一发现 FFmpeg 工具、验证 H.264 编码器，并在硬件编码失败时回退到 CPU。

探测通过实际编码短片完成，既检查 FFmpeg 构建是否包含编码器，也检查当前驱动
和设备是否能用。结果在进程内缓存，供录制与转码共享，避免重复初始化硬件。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Iterable, Sequence

from .config import load_config
from .song_library import PROJECT_ROOT


# 自动选择的优先级；用户明确指定且探测通过的编码器优先于这个顺序。
ENCODER_ORDER = ("h264_nvenc", "h264_qsv", "h264_amf", "libx264")
ENCODER_NAMES = {
    "h264_nvenc": "NVIDIA NVENC",
    "h264_qsv": "Intel Quick Sync",
    "h264_amf": "AMD AMF",
    "libx264": "CPU Software",
}
_CAPABILITY_CACHE: dict[str, "FFmpegCapabilities"] = {}


@dataclass(frozen=True)
class EncoderProbe:
    """一次编码器试运行结果；reason 保存不可用原因，供界面或日志解释。"""
    codec: str
    name: str
    available: bool
    reason: str = ""

    def to_dict(self) -> dict:
        """转换为可直接序列化的字典，保留全部探测字段。"""
        return asdict(self)


@dataclass(frozen=True)
class FFmpegCapabilities:
    """某个 FFmpeg 路径下的工具信息、全部探测结果和最终选择。"""
    ffmpeg: str
    ffprobe: str | None
    version: str
    encoders: tuple[EncoderProbe, ...]
    selected: str

    def to_dict(self) -> dict:
        """输出工具状态，并附加所选编码器的展示名称。"""
        return {
            "ffmpeg": self.ffmpeg,
            "ffprobe": self.ffprobe,
            "version": self.version,
            "encoders": [encoder.to_dict() for encoder in self.encoders],
            "selected": self.selected,
            "selected_name": ENCODER_NAMES.get(self.selected, self.selected),
        }


def _tool_roots() -> list[Path]:
    """按共享工具目录、项目工具目录的优先级返回去重后的绝对路径。"""
    roots = [
        PROJECT_ROOT.parent / "required-programs" / ".tools",
        PROJECT_ROOT / ".tools",
    ]
    unique: list[Path] = []
    for root in roots:
        resolved = root.resolve()
        if resolved not in unique:
            unique.append(resolved)
    return unique


def _versioned_candidates(root: Path, family: str, executable: str) -> Iterable[Path]:
    """按版本目录名倒序枚举可执行文件候选；这里按名称排序，不解析语义版本。"""
    base = root / family
    if not base.is_dir():
        return ()
    return (
        path / executable
        for path in sorted(base.iterdir(), reverse=True)
        if path.is_dir()
    )


def find_binary(tool: str, extra_roots: Sequence[str | Path] = ()) -> str | None:
    """定位工具：环境变量覆盖 → 附加/发行包目录 → Majdata 内置目录 → PATH。

    tool 是不带扩展名的工具名，如 ffmpeg 或 ffprobe。只检查文件存在，
    不在此执行工具；未找到返回 None，Windows 的 .exe 后缀由函数补齐。
    """
    env_name = f"MRA_{tool.upper()}"
    override = os.environ.get(env_name)
    if override and Path(override).is_file():
        return str(Path(override).resolve())

    executable = f"{tool}.exe" if os.name == "nt" else tool
    roots = [Path(root) for root in extra_roots] + _tool_roots()
    for root in roots:
        direct = root / executable
        if direct.is_file():
            return str(direct.resolve())
        for family in ("ffmpeg", "ffprobe"):
            for candidate in _versioned_candidates(root, family, executable):
                if candidate.is_file():
                    return str(candidate.resolve())
        for family in ("majdataviewx", "majdata"):
            base = root / family
            if not base.is_dir():
                continue
            for version in sorted(base.iterdir(), reverse=True):
                candidates = (
                    version / executable,
                    version / "MajdataView_Data" / "StreamingAssets" / executable,
                    version / "Majdata" / "MajdataView_Data" / "StreamingAssets" / executable,
                )
                for candidate in candidates:
                    if candidate.is_file():
                        return str(candidate.resolve())
    return shutil.which(executable) or shutil.which(tool)


def require_binary(tool: str, extra_roots: Sequence[str | Path] = ()) -> str:
    """返回必需工具路径，找不到时抛出带配置提示的 FileNotFoundError。"""
    result = find_binary(tool, extra_roots)
    if result:
        return result
    raise FileNotFoundError(f"未找到 {tool}；请使用完整发行包或设置 MRA_{tool.upper()}")


def _short_reason(stderr: str) -> str:
    """只保留最后一条非空错误及最多 300 个字符，避免日志被 FFmpeg 输出淹没。"""
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    return lines[-1][:300] if lines else "试编码失败"


def _probe_encoder(ffmpeg: str, codec: str, timeout: float = 10) -> EncoderProbe:
    """在 timeout 秒内试编码三帧合成画面，以实际成功与否确认编码器可用性。"""
    # lavfi 的 nullsrc 合成 0.1s 的 256×256 空白测试源；只编码 3 帧且用
    # -f null 丢弃输出，因此验证的是编码器初始化与首帧写出，而非生成真实文件。
    command = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "nullsrc=s=256x256:d=0.1:r=30",
        *encoder_args(codec, "high", purpose="recording"),
        "-frames:v", "3", "-f", "null", "-",
    ]
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            encoding="utf-8", errors="replace",
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return EncoderProbe(codec, ENCODER_NAMES[codec], False, str(exc))
    return EncoderProbe(
        codec,
        ENCODER_NAMES[codec],
        result.returncode == 0,
        "" if result.returncode == 0 else _short_reason(result.stderr),
    )


def _ffmpeg_version(ffmpeg: str) -> str:
    """提取版本横幅中的版本号；工具无法运行或格式未知时保留 unknown。"""
    try:
        result = subprocess.run(
            [ffmpeg, "-version"], capture_output=True, text=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            encoding="utf-8", errors="replace",
        )
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    first = result.stdout.splitlines()[0] if result.stdout else ""
    match = re.search(r"ffmpeg version\s+([^\s]+)", first)
    return match.group(1) if match else "unknown"


def detect_capabilities(
    ffmpeg: str | None = None,
    ffprobe: str | None = None,
    preference: str | None = None,
    *,
    refresh: bool = False,
) -> FFmpegCapabilities:
    """探测并选择编码器；refresh 可绕过按工具路径和偏好保存的进程内缓存。

    显式偏好不可用时按 ENCODER_ORDER 自动选择。若全部试编码失败，selected
    仍设为 libx264 供调用方尝试；实际可用状态应查看 encoders 中的探测结果。
    """
    resolved_ffmpeg = str(Path(ffmpeg or require_binary("ffmpeg")).resolve())
    resolved_ffprobe = ffprobe or find_binary("ffprobe")
    configured = preference or load_config()[0].get("encoder", "auto")
    cache_key = f"{resolved_ffmpeg}|{configured}"
    if not refresh and cache_key in _CAPABILITY_CACHE:
        return _CAPABILITY_CACHE[cache_key]

    probes = tuple(_probe_encoder(resolved_ffmpeg, codec) for codec in ENCODER_ORDER)
    available = {probe.codec for probe in probes if probe.available}
    if configured != "auto" and configured in available:
        selected = configured
    else:
        selected = next((codec for codec in ENCODER_ORDER if codec in available), "libx264")
    capabilities = FFmpegCapabilities(
        ffmpeg=resolved_ffmpeg,
        ffprobe=str(Path(resolved_ffprobe).resolve()) if resolved_ffprobe else None,
        version=_ffmpeg_version(resolved_ffmpeg),
        encoders=probes,
        selected=selected,
    )
    _CAPABILITY_CACHE[cache_key] = capabilities
    return capabilities


def encoder_args(codec: str, quality: str = "high", purpose: str = "transcode") -> list[str]:
    """将统一质量档映射为不同编码器的 FFmpeg 参数列表。

    CQ、global_quality、QP 和 CRF 是各编码器自己的质量尺度，不能直接等同。
    软件实时录制使用 ultrafast/zerolatency 降低积压，普通转码使用 veryfast；
    未知质量回到 high，未知编码器进入 libx264 分支。
    """
    quality_values = {
        "balanced": {"cq": "22", "qsv": "22", "crf": "21"},
        "high": {"cq": "18", "qsv": "18", "crf": "18"},
        "maximum": {"cq": "15", "qsv": "15", "crf": "15"},
    }
    values = quality_values.get(quality, quality_values["high"])
    if codec == "h264_nvenc":
        # NVENC 用 VBR + 恒定质量；-b:v 0 表示不设码率上限，实际画质由 CQ 值单独决定。
        args = [
            "-c:v", codec, "-preset", "p4", "-tune", "hq",
            "-rc:v", "vbr", "-cq:v", values["cq"], "-b:v", "0",
        ]
    elif codec == "h264_qsv":
        args = [
            "-c:v", codec, "-preset", "medium",
            "-global_quality", values["qsv"],
        ]
    elif codec == "h264_amf":
        # AMF 用固定量化步长 (cqp)：QP 越小画质越高。I/P/B 帧按 +0/+2/+4
        # 逐层放宽，形成常见的质量梯度，把更多压缩压力让给 P/B 帧。
        base = int(values["cq"])
        args = [
            "-c:v", codec, "-quality", "quality", "-rc", "cqp",
            "-qp_i", str(base), "-qp_p", str(base + 2), "-qp_b", str(base + 4),
        ]
    else:
        preset = "ultrafast" if purpose == "recording" else "veryfast"
        args = ["-c:v", "libx264", "-preset", preset, "-crf", values["crf"]]
        if purpose == "recording":
            args += ["-tune", "zerolatency"]
    return args


CommandFactory = Callable[[str], list[str]]


def run_with_fallback(
    command_factory: CommandFactory,
    *,
    ffmpeg: str | None = None,
    preference: str | None = None,
    cwd: str | Path | None = None,
    timeout: float | None = None,
) -> tuple[subprocess.CompletedProcess, str]:
    """执行 command_factory(codec) 构建的命令，返回成功进程结果及实际编码器。

    首选硬件失败后只重试一次 libx264；工厂应生成可重复执行、包含输出覆盖
    策略的完整命令。timeout 是每次尝试的秒数，全部失败时合并原因并抛异常。
    """
    capabilities = detect_capabilities(ffmpeg=ffmpeg, preference=preference)
    attempts = [capabilities.selected]
    if capabilities.selected != "libx264":
        attempts.append("libx264")
    errors: list[str] = []
    for codec in attempts:
        command = command_factory(codec)
        try:
            result = subprocess.run(
                command,
                cwd=cwd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            errors.append(f"{codec}: {exc}")
            continue
        if result.returncode == 0:
            return result, codec
        errors.append(f"{codec}: {_short_reason(result.stderr)}")
    if "result" not in locals():
        raise RuntimeError("; ".join(errors))
    raise subprocess.CalledProcessError(
        result.returncode,
        result.args,
        output=result.stdout,
        stderr="; ".join(errors),
    )


def clear_capability_cache() -> None:
    """清空进程内探测缓存，用于配置、驱动或工具状态改变后的重新检测。"""
    _CAPABILITY_CACHE.clear()
