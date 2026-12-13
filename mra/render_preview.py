#!/usr/bin/env python3
"""
MajdataViewX 谱面预览视频录制
==============================
通过 MajdataViewX 的 WebSocket 接口自动录制谱面预览视频，并兼容旧版 HTTP 接口。
流程: 定位 Release 随附工具 → 准备素材 → 启动并探测接口 → 录制 → 验证并裁切。
旧 HTTP 接口先经官方桥接器转换谱面并混入键音；WebSocket 接口直接传递谱面文本。
录制完成后生成 outputs/{难度}/video/preview.mp4。

编码器与回退：所有 FFmpeg 调用都经由 ffmpeg_capabilities —— 先做真实试编码探测，
按配置偏好选择硬件编码器，运行失败自动回退到 CPU 版 libx264；本模块只负责组装
参数并调用，具体回退发生在 run_with_fallback()/encoder_args() 内部。
临时文件生命周期：录制素材、命名管道接收端与原始输出都放在系统临时目录，由
TemporaryDirectory 统一回收；预览与裁切成品先写 .cropping 临时名，成功后才替换
到最终路径，保证任何失败都不会留下半成品视频。
"""

import argparse
import base64
import ctypes
import hashlib
import json
import math
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
import warnings
from pathlib import Path

import numpy as np
from scipy.io import wavfile
from scipy.io.wavfile import WavFileWarning
from scipy.signal import resample_poly

from .config import load_config
from .difficulty import (default_target_difficulties, difficulty_name,
                         legacy_difficulty_path, preview_video_path)
from .ffmpeg_capabilities import detect_capabilities, encoder_args, run_with_fallback
from .simai_parser import parse_maidata
from .song_library import PROJECT_ROOT, discover_song_folders


# 本模块调用的二进制（MajdataViewX / 桥接器 / ffmpeg / ffprobe）全部来自随
# Release 分发的 .tools 目录，不联网下载；MAJDATA_VERSION / FFPROBE_VERSION
# 字符串即工具在 .tools 下的版本子目录名，方便并行存放多版本。
ROOT = PROJECT_ROOT
MAJDATA_VERSION = "6.0.0"
FFPROBE_VERSION = "6.1.1"
# 工具根有两处：项目内 .tools（本地开发构建）与上级目录 required-programs/.tools
# （发行包共享），查找顺序与去重逻辑见 tools_roots()。
LOCAL_TOOLS_ROOT = ROOT / ".tools"
SIBLING_TOOLS_ROOT = ROOT.parent / "required-programs" / ".tools"
BRIDGE_PROJECT = ROOT / "tools" / "src" / "majdata_bridge" / "MajdataBridge.csproj"
# 两代录制控制接口并存：旧 MajdataView 只监听本机 HTTP（见 post_record），
# 新版 MajdataViewX 改用 127.0.0.1:8083/majdata 的 WebSocket 控制通道
# （见 SimpleWebSocket / post_record_majdatax）。启动后按此顺序轮询探测。
HTTP_URL = "http://localhost:8013/"
MAJDATA_X_WS_HOST = "127.0.0.1"
MAJDATA_X_WS_PORT = 8083
MAJDATA_X_WS_PATH = "/majdata"
# 录制时的视图默认参数（与 Majdata 编辑器风格一致）：tap/touch 下落速度、
# 背景压暗系数 0.5 用于突出判定区；两代接口共用同一组数值。
DEFAULT_TAP_SPEED = 7.5
DEFAULT_TOUCH_SPEED = 7.5
DEFAULT_BACKGROUND_COVER = 0.5
# 是否回放背景 PV：默认关闭，录制画面上只保留封面图，避免歌词/特效干扰预览。
ENABLE_PV_PLAYBACK = False

# 启动即读取一次全局配置：录制分辨率/帧率/质量档与编码器偏好在此展开为模块
# 常量。encoder 为 "auto" 或具体 h264_* 名称，能否真正启用由探测结果决定。
APP_CONFIG, CONFIG_WARNINGS = load_config()
RECORDING_CONFIG = APP_CONFIG["recording"]
RECORD_WIDTH = int(RECORDING_CONFIG["width"])
RECORD_HEIGHT = int(RECORDING_CONFIG["height"])
RECORD_FPS = int(RECORDING_CONFIG["fps"])
RECORD_QUALITY = str(RECORDING_CONFIG["quality"])
ENCODER_PREFERENCE = str(APP_CONFIG["encoder"])

# 录制后输出给前端的实际预览视频裁剪。
# MajdataViewX 的 16:9 画面左右有参数区；取中心正方形能完整保留圆形游戏界面。
ENABLE_OUTPUT_CROP = True

# MajdataEdit 的官方录制流程默认会把键音混入 out.wav。HTTP 录制接口没有
# 独立的键音参数，因此这里显式生成同类音轨；改为 False 可录制纯 BGM。
ENABLE_KEY_SOUNDS = True
KEY_SOUND_VOLUME = 0.7
# 前导静音秒数：音频比谱面起点提前开始，用来承载开始提示音并给编码器预热；
# prepare_audio 的 adelay、mix_key_sounds 的键音平移与旧接口的 ticks 预约
# 都引用此值，修改前需要三处联动考虑。
RECORDING_LEAD_IN_SECONDS = 5.0
# 裁切产物的音频码率：纯伴奏场景 256k 在体积与听感间取平衡。
PREVIEW_AUDIO_BITRATE = "256k"

def recorder_ffmpeg_arguments(codec: str = "libx264",
                              quality: str = RECORD_QUALITY) -> str:
    """生成交给 MajdataView 的 FFmpeg 参数模板，花括号参数由录制器运行时填入。

    输入为命名管道中的 RGBA 原始帧和准备好的音频；vflip 修正 Unity 帧方向，
    固定帧率和 yuv420p 输出供浏览器播放，faststart 把 MP4 索引前移以便流式读取。

    模板里的 {0}…{4} 是留给录制端的占位符（故在 Python f-string 中写双花括号
    转义为单个花括号）：{0}x{1} 为画面像素尺寸、{2} 为混好键音的音频路径、
    {3} 为输出 MP4、{4} 为录制时长秒数（4 位小数）。视频编码参数由
    encoder_args(codec, quality, purpose="recording") 展开，即把统一质量档
    翻译成所选编码器（NVENC/QSV/AMF/libx264）各自的 CQ/CRF 等参数再拼入模板。
    """
    video_args = " ".join(encoder_args(codec, quality, purpose="recording"))
    # 拼接出的完整模板自左向右：先声明命名管道中的 rawvideo RGBA 输入
    # （-f/-vcodec/-pix_fmt/-s/-r，管道名 \\.\pipe\majdataRec 为录制器约定），
    # 再挂上音频输入 {2}；-vf vflip 翻转 Unity 输出画面；-pix_fmt yuv420p 与
    # cfr 固定帧率保证浏览器兼容；-t {4} 限定时长让编码在指定秒数停止。
    return (
        f'-hide_banner -y -f rawvideo -vcodec rawvideo -pix_fmt rgba '
        f'-s "{{0}}x{{1}}" -r {RECORD_FPS} -i \\\\.\\pipe\\majdataRec -i "{{2}}" '
        f'-vf "vflip" {video_args} '
        f'-pix_fmt yuv420p -r {RECORD_FPS} -fps_mode cfr -t "{{4:0.0000}}" '
        f'-b:a 320k -c:a aac -movflags +faststart "{{3}}"'
    )


# 保留公开常量供旧调用方读取；实际录制会在 configure_recorder() 中按机器能力生成。
RECORDER_FFMPEG_ARGUMENTS = recorder_ffmpeg_arguments()


def tools_roots() -> list[Path]:
    """按共享目录优先、项目内目录其次的顺序返回去重后的工具根路径。"""
    roots: list[Path] = []
    for candidate in (SIBLING_TOOLS_ROOT, LOCAL_TOOLS_ROOT):
        resolved = candidate.resolve()
        if resolved not in roots:
            roots.append(resolved)
    return roots


def default_majdata_home() -> Path:
    """寻找受支持的新旧安装目录；未找到时返回新版的预期路径供后续报错。"""
    for tools_root in tools_roots():
        candidate = tools_root / "majdataviewx" / MAJDATA_VERSION
        if (candidate / "MajdataView.exe").exists():
            return candidate
    # 兼容手工安装在旧目录中的版本；Release 始终使用 majdataviewx/。
    for tools_root in tools_roots():
        legacy = tools_root / "majdata" / "4.3.1" / "Majdata"
        if (legacy / "MajdataView.exe").exists():
            return legacy
    return LOCAL_TOOLS_ROOT / "majdataviewx" / MAJDATA_VERSION


def bridge_candidates() -> list[Path]:
    """列出发行包桥接器的 EXE/DLL 候选，兼容独立可执行文件和 dotnet 宿主。"""
    candidates: list[Path] = []
    for tools_root in tools_roots():
        output = tools_root / "majdata_bridge"
        for candidate in (output / "MajdataBridge.exe", output / "MajdataBridge.dll"):
            if candidate.resolve() not in [p.resolve() for p in candidates]:
                candidates.append(candidate)
    return candidates


def find_executable(name: str, majdata_home: Path | None = None):
    """优先使用指定 Majdata 自带工具，再查发行包 ffprobe 目录和系统 PATH。"""
    if majdata_home:
        bundled = majdata_home / name
        if bundled.exists():
            return str(bundled)
        bundled = majdata_home / "MajdataView_Data" / "StreamingAssets" / name
        if bundled.exists():
            return str(bundled)
    for tools_root in tools_roots():
        bundled = tools_root / "ffprobe" / FFPROBE_VERSION / name
        if bundled.exists():
            return str(bundled)
    return shutil.which(name)


def configure_recorder(majdata_home: Path) -> Path:
    """将实际试编码通过的编码器参数写入 Majdata 录制配置，返回配置文件路径。

    仅在内容变化时写入，避免无谓改动工具文件；工具或配置缺失则立即报错。
    """
    arguments_path = (
        majdata_home / "MajdataView_Data" / "StreamingAssets" / "ffarguments.txt"
    )
    if not arguments_path.exists():
        raise FileNotFoundError(f"缺少 MajdataView 录制配置: {arguments_path}")
    ffmpeg = find_executable("ffmpeg.exe", majdata_home) or find_executable(
        "ffmpeg", majdata_home,
    )
    if not ffmpeg:
        raise FileNotFoundError("MajdataView 目录中没有可用的 FFmpeg")
    capabilities = detect_capabilities(
        ffmpeg=ffmpeg,
        preference=ENCODER_PREFERENCE,
    )
    arguments = recorder_ffmpeg_arguments(capabilities.selected)
    current = arguments_path.read_text(encoding="utf-8").strip()
    if current != arguments:
        arguments_path.write_text(arguments + "\n", encoding="utf-8")
    print(
        f"  录制编码器: {capabilities.to_dict()['selected_name']} "
        f"({capabilities.selected})",
    )
    return arguments_path


def require_majdata_view() -> Path:
    """找到 Release 随附的 MajdataViewX；运行时不再下载第三方工具。"""
    env_home = os.environ.get("MAJDATA_HOME")
    if env_home:
        home = Path(env_home).expanduser().resolve()
        if not (home / "MajdataView.exe").exists():
            raise FileNotFoundError(f"MAJDATA_HOME 中没有 MajdataView.exe: {home}")
        return home

    detected_home = default_majdata_home()
    if (detected_home / "MajdataView.exe").exists():
        return detected_home
    raise FileNotFoundError(
        "未找到 MajdataViewX。请使用 GitHub Releases 中的 Windows x64 完整包。"
    )


def require_ffprobe() -> str:
    """找到 Release 随附的 ffprobe；允许用户显式配置系统 PATH。"""
    executable = find_executable("ffprobe.exe") or find_executable("ffprobe")
    if executable:
        return executable
    raise FileNotFoundError(
        "未找到 ffprobe。请使用 GitHub Releases 中的 Windows x64 完整包。"
    )


def build_bridge() -> Path:
    """复用不早于 C# 源码的桥接程序，否则用 .NET SDK 发布 Windows 自包含版本。"""
    sources = list(BRIDGE_PROJECT.parent.glob("*.cs")) + [BRIDGE_PROJECT]
    # 新鲜度判断：只要任一 C# 源码的修改时间晚于现有产物，就认为需要重新发布，
    # 避免静默使用与源码不一致的旧桥接器（比较见下方 all(...)）。
    for candidate in bridge_candidates():
        if candidate.exists() and all(candidate.stat().st_mtime >= p.stat().st_mtime for p in sources):
            return candidate
    if not shutil.which("dotnet"):
        raise RuntimeError("未找到 .NET SDK，无法调用 MajdataEdit 的官方谱面解析器")
    bridge_output = LOCAL_TOOLS_ROOT / "majdata_bridge"
    bridge_output.mkdir(parents=True, exist_ok=True)
    # dotnet publish 命令组装：Release + win-x64 自包含单文件（无需目标机安装
    # .NET）；PublishTrimmed=false 防止裁剪掉运行时反射需要的桥接类型。发布
    # 产物直接落到发行包工具目录，后续按 EXE/DLL 两种宿主形态复用。
    subprocess.run(
        [
            "dotnet", "publish", str(BRIDGE_PROJECT),
            "-c", "Release",
            "-r", "win-x64",
            "--self-contained", "true",
            "-p:PublishSingleFile=true",
            "-p:PublishTrimmed=false",
            "-o", str(bridge_output),
        ],
        cwd=ROOT,
        check=True,
    )
    for candidate in (bridge_output / "MajdataBridge.exe", bridge_output / "MajdataBridge.dll"):
        if candidate.exists():
            return candidate
    raise FileNotFoundError(f"未生成 MajdataBridge: {bridge_output}")


def convert_maidata(majdata_home: Path, song_dir: Path, difficulty: int,
                    output_path: Path | None = None) -> Path:
    """通过官方解析器桥接程序将指定难度转换为 JSON，返回实际输出路径。"""
    bridge = build_bridge()
    output = output_path or song_dir / "majdata.json"
    # 命令行按宿主形态组装：独立 EXE 直接执行；只有 .dll（框架依赖发布）时
    # 用 dotnet 当宿主。参数顺序固定为 桥接器 → Majdata 根 → maidata.txt →
    # 难度号 → 输出 JSON，由 C# 端按位置解析；check=True 让失败立即抛异常。
    command = (
        [str(bridge), str(majdata_home), str(song_dir / "maidata.txt"), str(difficulty), str(output)]
        if bridge.suffix.lower() == ".exe" else
        ["dotnet", str(bridge), str(majdata_home), str(song_dir / "maidata.txt"),
         str(difficulty), str(output)]
    )
    subprocess.run(command, cwd=ROOT, check=True)
    return output


def prepare_audio(majdata_home: Path, song_dir: Path,
                  work_dir: Path | None = None,
                  chart_json: Path | None = None) -> tuple[Path, bool]:
    """准备旧 HTTP 录制接口需要的 44.1 kHz WAV，返回 (路径, 本次是否新建)。

    原曲前补 RECORDING_LEAD_IN_SECONDS 秒静音以匹配录制时钟；启用键音时
    再按官方谱面 JSON 混音。已有 out.wav 直接复用，不重复延迟或叠加键音。
    """
    output = (work_dir or song_dir) / "out.wav"
    if output.exists():
        return output, False
    track = song_dir / "track.mp3"
    if not track.exists():
        raise FileNotFoundError(f"缺少音频: {track}")
    ffmpeg = find_executable("ffmpeg.exe", majdata_home) or find_executable("ffmpeg", majdata_home)
    if not ffmpeg:
        raise RuntimeError("未找到 FFmpeg")
    # FFmpeg 命令组：-af adelay 以毫秒为单位把整轨整体后移（all=1 覆盖所有声道），
    # 使音频起点对齐录制时钟的预约时刻；-ar 44100 固定旧接口约定的采样率；
    # -y 允许覆盖同目录下可能残留的同名中间产物。
    subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(track),
         "-af", f"adelay={int(RECORDING_LEAD_IN_SECONDS * 1000)}:all=1",
         "-ar", "44100", str(output)],
        cwd=song_dir,
        check=True,
    )
    if ENABLE_KEY_SOUNDS:
        if chart_json is None:
            raise ValueError("启用键音时必须提供 majdata.json")
        mix_key_sounds(majdata_home, chart_json, output)
    return output, True


def build_key_sound_events(chart_data: dict) -> tuple[dict[float, set[str]], list[tuple[float, float]]]:
    """将官方 JSON 转成键音时间线：返回瞬时音效字典和 Touch Hold 起止区间。

    字典键为 JSON 时间基准下的秒数，值为同一时刻需播放的音效名称集合；
    集合去除同一音效的重复触发。五秒录制前导由混音阶段统一添加。
    """
    events: dict[float, set[str]] = {}
    touch_holds: list[tuple[float, float]] = []
    # 同时刻的 Touch/Touch Hold 共用一次 touch.wav，先独立收集判定时刻，
    # 避免多押时叠加相同音效导致音量异常。
    touch_sound_times: set[float] = set()

    def time_key(at: float) -> float:
        """将秒数收敛到微秒级键，消除浮点运算造成的近似同时刻分裂。"""
        return round(float(at), 6)

    def add(at: float, *sounds: str):
        """忽略负时间，把该时刻的音效并入集合。"""
        if at < 0:
            return
        events.setdefault(time_key(at), set()).update(sounds)

    def add_touch_sound(at: float):
        """记录非负的 Touch 判定时刻，稍后统一生成共享音效。"""
        if at >= 0:
            touch_sound_times.add(time_key(at))

    def add_head(at: float, note: dict):
        """添加 Tap/Hold/Slide 头判定，按 Break 和 EX 标记组合所需键音。"""
        add(at, "answer")
        if note.get("isBreak"):
            add(at, "break", "judge_break")
        if note.get("isEx"):
            add(at, "judge_ex")
        if not note.get("isBreak") and not note.get("isEx"):
            add(at, "judge")

    for group in chart_data.get("timingList", []):
        at = float(group.get("time", 0.0))
        for note in group.get("noteList", []):
            note_type = int(note.get("noteType", -1))
            if note_type in (0, 2):  # Tap / Hold
                add_head(at, note)
                if note_type == 2 and float(note.get("holdTime", 0.0)) > 0:
                    release = at + float(note["holdTime"])
                    add(release, "answer")
                    if not note.get("isBreak") and not note.get("isEx"):
                        add(release, "judge")
            elif note_type == 1:  # Slide
                if not note.get("isSlideNoHead"):
                    add_head(at, note)
                slide_start = float(note.get("slideStartTime", at))
                add(slide_start, "break_slide_start" if note.get("isSlideBreak") else "slide")
                if note.get("isSlideBreak"):
                    slide_end = slide_start + float(note.get("slideTime", 0.0))
                    add(slide_end, "break_slide", "judge_break_slide")
            elif note_type == 3:  # Touch
                add(at, "answer")
                add_touch_sound(at)
                if note.get("isHanabi"):
                    add(at, "hanabi")
            elif note_type == 4:  # Touch Hold
                duration = max(0.0, float(note.get("holdTime", 0.0)))
                add(at, "answer")
                add_touch_sound(at)
                if duration:
                    touch_holds.append((at, at + duration))
                    add(at + duration, "answer")
                    if note.get("isHanabi"):
                        add(at + duration, "hanabi")

    for at in touch_sound_times:
        add(at, "touch")

    return events, touch_holds


def _audio_as_float(data: np.ndarray) -> np.ndarray:
    """将读取到的音频转换为 float32 双声道，单声道复制、更多声道取前两个。

    整数样本按数据类型幅度归一化，浮点样本保留原幅度；削波留给最终混音输出。
    """
    if np.issubdtype(data.dtype, np.floating):
        result = data.astype(np.float32, copy=False)
    else:
        info = np.iinfo(data.dtype)
        result = data.astype(np.float32) / max(abs(info.min), info.max)
    if result.ndim == 1:
        result = np.column_stack((result, result))
    elif result.shape[1] > 2:
        result = result[:, :2]
    return result


def mix_key_sounds(majdata_home: Path, chart_json: Path, output: Path) -> None:
    """在准备好的 WAV 上叠加 Majdata 内置键音，并原地写回 16 位 PCM。

    各音效只读一次并重采样到主音轨采样率；超出主音轨末尾的部分裁掉，
    不扩展录制时长。最终统一限制到 [-1, 1]，避免多音效叠加后整数溢出。
    """
    sample_rate, base_data = wavfile.read(output)
    mixed = _audio_as_float(base_data).copy()
    chart_data = json.loads(chart_json.read_text(encoding="utf-8"))
    events, touch_holds = build_key_sound_events(chart_data)
    sfx_root = majdata_home / "SFX"
    cache: dict[str, np.ndarray] = {}

    def load_sfx(name: str) -> np.ndarray:
        """按名称缓存双声道音效；用最简整数重采样比减少多相滤波计算量。"""
        if name in cache:
            return cache[name]
        path = sfx_root / f"{name}.wav"
        if not path.exists():
            raise FileNotFoundError(f"缺少 Majdata 键音: {path}")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", WavFileWarning)
            rate, data = wavfile.read(path)
        sound = _audio_as_float(data)
        if rate != sample_rate:
            divisor = math.gcd(rate, sample_rate)
            sound = resample_poly(sound, sample_rate // divisor, rate // divisor, axis=0)
        cache[name] = sound.astype(np.float32, copy=False)
        return cache[name]

    def overlay(sound: np.ndarray, at: float, volume: float = KEY_SOUND_VOLUME):
        """把秒数四舍五入到样本位置，按指定音量叠加到已有音轨范围内。"""
        start = round(at * sample_rate)
        if start >= len(mixed):
            return
        end = min(start + len(sound), len(mixed))
        mixed[start:end] += sound[:end - start] * volume

    # 开始提示音位于固定五秒前导内，其他键音整体后移到歌曲的录制起点。
    overlay(load_sfx("track_start"), 0.0)
    for at, names in sorted(events.items()):
        for name in sorted(names):
            volume = KEY_SOUND_VOLUME * (0.75 if name == "break" else 1.0)
            overlay(load_sfx(name), RECORDING_LEAD_IN_SECONDS + at, volume)
    for start, end in touch_holds:
        riser = load_sfx("touchHold_riser")
        length = max(0, round((end - start) * sample_rate))
        overlay(riser[:length], RECORDING_LEAD_IN_SECONDS + start)

    wavfile.write(output, sample_rate, (np.clip(mixed, -1.0, 1.0) * 32767).astype(np.int16))


def _find_pv(song_dir: Path) -> Path | None:
    """按约定文件名查找背景视频；没有背景视频时返回 None。"""
    for name in ("pv.mp4", "mv.mp4", "bg.mp4"):
        path = song_dir / name
        if path.exists():
            return path
    return None


def prepare_recording_assets(ffmpeg: str, song_dir: Path, work_dir: Path) -> Path | None:
    """复制背景图片，并在启用 PV 时生成适合 Unity 解码的恒定帧率视频副本。

    重建时间戳并从零起算，移除背景视频音轨，避免与实际曲目音频重复播放。
    未启用或未找到 PV 时返回 None，已复制的封面仍供录制使用。
    """
    for stem in ("Cover", "bg"):
        for extension in (".png", ".jpg", ".jpeg"):
            source = song_dir / f"{stem}{extension}"
            if source.exists():
                shutil.copy2(source, work_dir / source.name)
                break

    if not ENABLE_PV_PLAYBACK:
        return None

    source_pv = _find_pv(song_dir)
    if source_pv is None:
        return None

    output = work_dir / "pv.mp4"
    # PV 复制的目的：把可变帧率/可变时长的源视频统一成固定 RECORD_FPS 的版本，
    # 便于录制器按谱面节拍对齐；编码器由 run_with_fallback 实际探测结果决定。
    def command(codec: str) -> list[str]:
        # Unity 内置视频解码对 H.264 基线档（profile baseline / level 4.2）的
        # 兼容性最好，该组参数只在软件编码 libx264 时追加；硬件编码器自带
        # 兼容配置，无需这些约束。
        profile_args = (
            ["-profile:v", "baseline", "-level:v", "4.2"]
            if codec == "libx264" else []
        )
        return [
            ffmpeg,
            "-hide_banner", "-loglevel", "error", "-y",
            "-fflags", "+genpts", "-i", str(source_pv),
            "-an", "-vf", f"setpts=PTS-STARTPTS,fps={RECORD_FPS}",
            # 输入头 -fflags +genpts 为无时间戳源生成 PTS；setpts=PTS-STARTPTS
            # 把时间基准归零，fps= 再把输出钉到目标帧率，得到恒定帧率副本。
            *encoder_args(codec, RECORD_QUALITY),
            *profile_args,
            # 输出侧：GOP 固定 2 秒（-g=帧率*2），视频时间刻度取毫秒级整数
            # （-video_track_timescale），降低非整帧率容器的播放抖动；
            # +faststart 前移 moov 索引，便于流式起播。
            "-pix_fmt", "yuv420p", "-g", str(RECORD_FPS * 2),
            "-video_track_timescale", str(RECORD_FPS * 1000),
            "-movflags", "+faststart", str(output),
        ]

    _, codec = run_with_fallback(
        command,
        ffmpeg=ffmpeg,
        preference=ENCODER_PREFERENCE,
        cwd=work_dir,
    )
    print(f"  PV 转码编码器: {codec}")
    return output


def http_ready() -> bool:
    """短超时检查旧 HTTP 服务是否返回 200，探测失败不打断启动轮询。"""
    try:
        with urllib.request.urlopen(HTTP_URL, timeout=2) as response:
            return response.status == 200
    except Exception:
        return False


def majdatax_ws_ready() -> bool:
    """只检查新版控制端口是否可连接；完整 WebSocket 握手在正式请求时执行。"""
    try:
        with socket.create_connection((MAJDATA_X_WS_HOST, MAJDATA_X_WS_PORT), timeout=1):
            return True
    except OSError:
        return False


class SimpleWebSocket:
    """面向 MajdataViewX 本地接口的最小 WebSocket 文本客户端。

    提供握手、单帧文本收发和关闭处理，按本地控制协议的消息方式工作；
    不是通用客户端，不实现分片消息重组或自动重连。
    关键属性：sock 为底层 TCP 套接字（带超时），host/port/path 记录握手端点；
    仅适用于回环地址的本地控制服务，不实现鉴权、压缩与代理。
    """

    def __init__(self, host: str, port: int, path: str, timeout: float = 10.0):
        """建立 TCP 连接并验证升级响应，timeout 是连接和初始读取的秒数。"""
        self.host = host
        self.port = port
        self.path = path
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(request.encode("ascii"))
        response = self._recv_http_response()
        accept = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        if " 101 " not in response or accept not in response:
            raise RuntimeError(f"MajdataViewX WebSocket 握手失败: {response.splitlines()[0] if response else '无响应'}")

    def _recv_http_response(self) -> str:
        """读取到 HTTP 头结束标记，握手头按 ISO-8859-1 解码。"""
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = self.sock.recv(4096)
            if not chunk:
                break
            data += chunk
        return data.decode("iso-8859-1", errors="replace")

    def _recv_exact(self, size: int) -> bytes:
        """应对 TCP 分包，累计读取恰好 size 字节；连接中断立即报错。"""
        data = b""
        while len(data) < size:
            chunk = self.sock.recv(size - len(data))
            if not chunk:
                raise RuntimeError("MajdataViewX WebSocket 连接已关闭")
            data += chunk
        return data

    def send_text(self, text: str) -> None:
        """发送 UTF-8 文本帧，按负载长度选择长度字段，并添加客户端随机掩码。"""
        payload = text.encode("utf-8")
        # 帧首字节 0x81 = FIN(0x80) | 文本 opcode(0x1)；客户端帧必须置掩码位
        # 0x80，负载超过 125/65535 字节时改用 16/64 位扩展长度字段。
        header = bytearray([0x81])
        if len(payload) < 126:
            header.append(0x80 | len(payload))
        elif len(payload) < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", len(payload)))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", len(payload)))
        # WebSocket 掩码按字节轮转异或（key[i % 4]），掩码与密文一起随帧发出。
        mask = os.urandom(4)
        masked = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
        self.sock.sendall(bytes(header) + mask + masked)

    def recv_text(self, timeout: float = 10.0) -> str:
        """读取下一条文本消息，处理关闭和 Ping 帧，退出时恢复原 socket 超时。"""
        old_timeout = self.sock.gettimeout()
        self.sock.settimeout(timeout)
        try:
            while True:
                first, second = self._recv_exact(2)
                opcode = first & 0x0F
                masked = bool(second & 0x80)
                length = second & 0x7F
                if length == 126:
                    length = struct.unpack("!H", self._recv_exact(2))[0]
                elif length == 127:
                    length = struct.unpack("!Q", self._recv_exact(8))[0]
                mask = self._recv_exact(4) if masked else b""
                payload = self._recv_exact(length) if length else b""
                if masked:
                    payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
                # opcode 0x1=文本、0x8=关闭、0x9=Ping；Ping 用空 Pong(0xA) 应答，
                # 其余 opcode（二进制/续帧等）一律跳过，符合单帧文本协议假定。
                if opcode == 0x1:
                    return payload.decode("utf-8", errors="replace")
                if opcode == 0x8:
                    raise RuntimeError("MajdataViewX WebSocket 已关闭")
                if opcode == 0x9:
                    self.sock.sendall(b"\x8a\x00")
        finally:
            self.sock.settimeout(old_timeout)

    def close(self) -> None:
        """尝试发出关闭帧后释放 socket，已断开的连接忽略发送错误。"""
        try:
            self.sock.sendall(b"\x88\x00")
        except OSError:
            pass
        self.sock.close()

    def __enter__(self):
        """允许用 with 管理连接生命周期。"""
        return self

    def __exit__(self, *_):
        """无论请求成功或抛错都关闭控制连接。"""
        self.close()


def majdatax_request(ws: SimpleWebSocket, request_type: int, request_data: dict | None,
                     expected: set[int] | None = None, timeout: float = 30.0) -> dict | None:
    """发送控制消息并等待指定响应类型，expected=None 表示无需等待回复。

    timeout 为整个等待阶段的秒数，以单调时钟计算剩余预算；其他通知继续跳过，
    服务端错误或等待超时分别抛异常，超时消息携带最后响应便于排查。
    """
    ws.send_text(json.dumps({
        "requestType": request_type,
        "requestData": request_data,
    }, ensure_ascii=False))
    if expected is None:
        return None
    deadline = time.monotonic() + timeout
    last_response: dict | None = None
    while time.monotonic() < deadline:
        remaining = max(0.1, deadline - time.monotonic())
        try:
            response = json.loads(ws.recv_text(timeout=remaining))
        except socket.timeout:
            break
        last_response = response
        response_type = int(response.get("responseType", -1))
        if response_type in expected:
            return response
        if response_type == 400:
            raise RuntimeError(f"MajdataViewX 返回错误: {response.get('responseData')}")
    raise TimeoutError(f"MajdataViewX 等待响应超时，最后响应: {last_response}")


def post_record(json_path: Path):
    """向旧 HTTP 接口提交录制请求，json_path 指向桥接器已生成的谱面。"""
    # 旧接口的时间基准是 .NET ticks：自公元 1 年起的 100 ns 单位。其中
    # 62135596800 秒是把 Unix 纪元(1970-01-01)平移回公元纪元的偏移；再追加
    # 5 秒预约，让录制端完成素材加载后正好从前导静音处开始捕捉。
    dotnet_ticks = int((time.time() + 62135596800 + 5) * 10_000_000)
    # 请求体字段：速度/背景压暗等播放参数与两代接口保持一致；jsonPath 指向
    # 桥接器已生成的谱面 JSON，startTime 固定为 0（&first Offset 由桥接器换算）。
    payload = {
        "audioSpeed": 1.0,
        "backgroundCover": DEFAULT_BACKGROUND_COVER,
        "comboStatusType": 0,
        "editorPlayMethod": 0,
        "control": 5,
        "jsonPath": str(json_path),
        "noteSpeed": DEFAULT_TAP_SPEED,
        "startAt": dotnet_ticks,
        "startTime": 0.0,
        "touchSpeed": DEFAULT_TOUCH_SPEED,
        "smoothSlideAnime": False,
    }
    request = urllib.request.Request(
        HTTP_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        if response.status != 200:
            raise RuntimeError(f"MajdataView 返回 HTTP {response.status}")


def read_maidata_line(content: str, name: str, default: str = "") -> str:
    """读取 &name= 后的单行元数据，缺失时使用 default。"""
    match = re.search(rf"&{re.escape(name)}=([^\n\r]*)", content)
    return match.group(1).strip() if match else default


def read_maidata_field(content: str, name: str, default: str = "") -> str:
    """读取可跨行的 maidata 字段，到下一行的 & 字段或文件结尾为止。"""
    match = re.search(rf"&{re.escape(name)}=(.+?)(?:\r?\n&|$)", content, re.DOTALL)
    return match.group(1).strip() if match else default


def find_recording_image(work_dir: Path) -> Path | None:
    """从临时素材中按 Cover、bg 及约定扩展名顺序选择封面。"""
    for stem in ("Cover", "bg"):
        for extension in (".png", ".jpg", ".jpeg"):
            path = work_dir / f"{stem}{extension}"
            if path.exists():
                return path
    return None


def majdatax_record_payload(song_dir: Path, difficulty: int, work_dir: Path,
                            pv_path: Path | None) -> tuple[dict, dict, dict]:
    """构造新版接口的 (设置, 素材加载, 录制播放) 三份请求数据。

    maidata 的 &first 作为秒级 Offset 原样传递，谱面保留原始多行文本；
    项目难度编号从 1 开始，传给 MajdataViewX 时转换为从 0 开始的编号。
    """
    content = (song_dir / "maidata.txt").read_text(encoding="utf-8")
    track = song_dir / "track.mp3"
    if not track.exists():
        raise FileNotFoundError(f"缺少音频: {track}")

    image_path = find_recording_image(work_dir)
    fumen = read_maidata_field(content, f"inote_{difficulty}")
    if not fumen:
        raise ValueError(f"maidata.txt 中缺少 &inote_{difficulty}")

    first = float(read_maidata_line(content, "first", "0") or 0)
    level = read_maidata_line(content, f"lv_{difficulty}", "0") or "0"
    designer = read_maidata_line(content, f"des_{difficulty}", "") or ""
    # 三份请求体分别对应控制协议的 设置 / 素材加载 / 录制播放 三类消息：
    # setting 携带视图与音量设置，load 声明音轨/封面/PV 素材，play 携带整份
    # 谱面文本与播放参数。新版接口不再经桥接器转 JSON，谱面以原始多行文本下发。
    setting = {
        "ViewSetting": {
            "TapSpeed": DEFAULT_TAP_SPEED,
            "TouchSpeed": DEFAULT_TOUCH_SPEED,
            "SmoothSlideAnime": False,
            "BackgroundDim": DEFAULT_BACKGROUND_COVER,
            "ComboStatusType": 0,
            "JudgeDisplayMode": 0,
            "AutoMode": 0,
            "OutputFps": RECORD_FPS,
            "ResizeBg": False,
            "UIType": 0,
            "GlobalAudioOffset": 0,
            "LegacySlideLayer": False,
        },
        "VolumeSetting": {
            "Answer": 0.8,
            "Break": 0.7,
            "Slide": 0.3,
            "Tap": 0.45,
            "Touch": 0.7,
            "Track": 0.9,
        },
    }
    # 素材加载体：封面缺失时给空串、PV 未启用或转码失败时为 None，录制端按
    # 空值降级回默认背景。
    load = {
        "TrackPath": str(track),
        "ImagePath": str(image_path) if image_path else "",
        "VideoPath": str(pv_path) if pv_path else None,
    }
    # 播放体：Mode 2 表示自动演示录制；难度编号由项目内 1 基转为 0 基传给录制
    # 端；Offset 原样透传谱面 &first 秒数；MaidataPath 指向含封面等素材的临时目录。
    play = {
        "Mode": 2,
        "StartAt": 0.0,
        "Speed": 1.0,
        "Title": read_maidata_line(content, "title", song_dir.name),
        "Artist": read_maidata_line(content, "artist", ""),
        "Offset": first,
        "Designer": designer,
        "Level": level,
        "Fumen": fumen,
        "Commands": [],
        "Difficulty": difficulty - 1,
        "MaidataPath": str(work_dir),
    }
    return setting, load, play


def post_record_majdatax(song_dir: Path, difficulty: int, work_dir: Path,
                         pv_path: Path | None) -> None:
    """按设置成功→素材加载完成→启动录制的顺序发送请求，避免加载未完成就播放。"""
    setting, load, play = majdatax_record_payload(song_dir, difficulty, work_dir, pv_path)
    with SimpleWebSocket(MAJDATA_X_WS_HOST, MAJDATA_X_WS_PORT, MAJDATA_X_WS_PATH, timeout=10) as ws:
        majdatax_request(ws, 0, setting, expected={200}, timeout=30)
        majdatax_request(ws, 1, load, expected={206}, timeout=60)
        majdatax_request(ws, 2, play, expected=None)


def video_is_complete(ffprobe: str, path: Path) -> bool:
    """用文件大小和可读取的 MP4 时长判断录制是否可用；超过一秒才接受。"""
    if not path.exists() or path.stat().st_size < 1024:
        return False
    result = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return False
    try:
        return float(result.stdout.strip()) > 1
    except ValueError:
        return False


def video_has_picture(ffmpeg: str, path: Path) -> bool:
    """检查开头数秒的画面。短谱面也要能取到样本，且无需解码整首歌。"""
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(path), "-an", "-frames:v", "4", "-vf",
         "fps=1,signalstats,metadata=print:key=lavfi.signalstats.YMAX",
         "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    maxima = [int(value) for value in re.findall(r"YMAX=(\d+)", result.stderr)]
    return bool(maxima) and max(maxima) > 32


def crop_recorded_preview(ffmpeg: str, source: Path, output: Path) -> None:
    """把录制画面裁成中央正方形，并重新编码成适合网页播放的预览视频。

    编码先写临时文件，成功后移到最终路径；关闭裁切选项时直接移动原视频。
    """
    if not ENABLE_OUTPUT_CROP:
        if output.exists():
            output.unlink()
        source.replace(output)
        return

    # 临时文件生命周期：先编码到 .cropping 临时名，成功后才替换为最终路径；
    # 若编码中断或失败，最终路径上不会留下半成品视频（替换前也清理旧残留）。
    temp_output = output.with_name(f"{output.stem}.cropping{output.suffix}")
    if temp_output.exists():
        temp_output.unlink()
    if output.exists():
        output.unlink()

    # 正方形边长取宽高较小值，偏移各留一半；例如 2560×1440 时左右各裁 560。
    crop_filter = "crop='min(iw,ih)':'min(iw,ih)':'(iw-min(iw,ih))/2':'(ih-min(iw,ih))/2'"
    def command(codec: str) -> list[str]:
        return [
            ffmpeg,
            "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(source),
            "-vf", crop_filter,
            *encoder_args(codec, RECORD_QUALITY),
            "-pix_fmt", "yuv420p",
            # 原录制 AAC 中的部分包可被 FFmpeg 容错解码，却会让 Chromium
            # 停播；最终重新编码音频，避免直接复制这些不兼容的数据包。
            "-c:a", "aac", "-b:a", PREVIEW_AUDIO_BITRATE,
            "-movflags", "+faststart",
            str(temp_output),
        ]

    _, codec = run_with_fallback(
        command,
        ffmpeg=ffmpeg,
        preference=ENCODER_PREFERENCE,
    )
    print(f"  最终裁切编码器: {codec}")
    temp_output.replace(output)


def move_windows_offscreen(pid: int):
    """将目标进程的可见窗口移到屏幕外，保持 Unity 渲染而不遮挡用户操作。"""
    if os.name != "nt":
        return
    user32 = ctypes.windll.user32
    callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def move_if_owned(hwnd, _):
        """仅移动属于给定 PID 的窗口，保持原尺寸且不抢占焦点。"""
        owner = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        # 放到整个虚拟桌面之外，即使录制 4K 也不会留下一截可见窗口。
        # SWP_NOSIZE|SWP_NOZORDER|SWP_NOACTIVATE，避免改变层叠顺序或抢占焦点。
        if owner.value == pid and user32.IsWindowVisible(hwnd):
            user32.SetWindowPos(hwnd, 0, -16000, -16000, 0, 0, 0x0001 | 0x0010 | 0x0040)
        return True

    user32.EnumWindows(callback_type(move_if_owned), 0)


def close_explorer_window_for_path(path: Path):
    """关闭 MajdataView 完成后自动打开的输出文件夹窗口，仅匹配给定绝对路径。"""
    if os.name != "nt":
        return
    target = str(path.resolve())
    escaped_target = target.replace("'", "''")
    command = (
        "$shell = New-Object -ComObject Shell.Application; "
        "foreach ($window in @($shell.Windows())) { "
        "  try { "
        "    $folder = $window.Document.Folder.Self.Path; "
        f"    if ($folder -and $folder -eq '{escaped_target}') {{ $window.Quit() }} "
        "  } catch { } "
        "}"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", command],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def render_window_size() -> tuple[int, int]:
    """返回录制宽高的实际像素值。"""
    # Unity 命令行尺寸本身已是渲染像素，再除以 Windows DPI 会错误降低分辨率。
    return RECORD_WIDTH, RECORD_HEIGHT


def stop_process_tree(process: subprocess.Popen):
    """录制结束或失败后终止仍存活的 Windows 进程树，释放 Unity 与编码资源。"""
    if process.poll() is not None:
        return
    # /T 连同子进程树一起结束，/F 强制终止；录制端可能残留 Unity 或编码子进程，
    # 只杀主 PID 无法保证命名管道与输出句柄被及时释放。
    subprocess.run(
        ["taskkill", "/PID", str(process.pid), "/T", "/F"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _recorded_frames(work_dir: Path) -> int:
    """读取本次录制的 FFmpeg 报告尾部。部分版本不写报告，此时只显示阶段。"""
    try:
        report = next(work_dir.glob("ffmpeg-*.log"))
        with report.open("rb") as stream:
            stream.seek(max(0, stream.seek(0, os.SEEK_END) - 32768))
            counts = re.findall(rb"\bframe=\s*(\d+)\s", stream.read())
            return int(counts[-1]) if counts else 0
    except (OSError, StopIteration):
        return 0


def record_preview(majdata_home: Path, song_dir: Path, difficulty: int,
                   force: bool = False, timeout: int = 900, *,
                   keep_original: bool = False, on_frame=None) -> Path:
    """完成单个难度的录制、画面验证和裁切，返回最终预览路径。

    非强制模式复用当前文件或迁移旧版文件。控制服务最多等待 90 秒；timeout
    单位为秒，只计提交录制之后的输出等待阶段。合成器可保留原画以免二次转码。
    """
    output = preview_video_path(song_dir, difficulty)
    legacy_output = legacy_difficulty_path(song_dir, difficulty, "_preview.mp4")
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists() and not force:
        print(f"  [{song_dir.name}] {difficulty_name(difficulty)} 已存在，跳过")
        return output
    if legacy_output.exists() and not force:
        legacy_output.replace(output)
        print(f"  [{song_dir.name}] 已整理旧版 {legacy_output.name} -> {output.relative_to(song_dir)}")
        return output

    viewer = majdata_home / "MajdataView.exe"
    ffprobe = find_executable("ffprobe.exe", majdata_home) or find_executable("ffprobe", majdata_home)
    ffmpeg = find_executable("ffmpeg.exe", majdata_home) or find_executable("ffmpeg", majdata_home)
    if not ffprobe:
        raise RuntimeError("未找到 ffprobe，无法确认视频编码是否完成")
    if not ffmpeg:
        raise RuntimeError("未找到 FFmpeg，无法检查录制画面")

    configure_recorder(majdata_home)
    # 录制成功后 MajdataViewX 会打开输出文件夹；使用系统临时目录可让资源管理器
    # 正常访问及关闭，并避免临时目录清理干扰正在浏览的歌曲库。
    with tempfile.TemporaryDirectory(prefix="mra-majdata-record-") as temp_dir:
        work_dir = Path(temp_dir)
        raw_output = work_dir / "out.mp4"
        pv_path = prepare_recording_assets(ffmpeg, song_dir, work_dir)
        if pv_path:
            print(f"  [{song_dir.name}] 已生成恒定 {RECORD_FPS} FPS 的录制用 PV")

        window_width, window_height = render_window_size()
        # 旧 HTTP 桥接器依赖 MajdataEdit.dll。升级后可能残留旧 DLL，优先识别新版。
        legacy_http_only = (
            (majdata_home / "MajdataEdit.dll").is_file()
            and not (majdata_home / "MajdataEdit-Neo.dll").is_file()
        )
        # 素材准备可能耗时，在启动前检查，避免把其他窗口的实时预览当作本次录制进程。
        if not legacy_http_only and majdatax_ws_ready():
            raise RuntimeError(
                f"MajdataViewX 控制端口 {MAJDATA_X_WS_PORT} 已被占用。"
                "请关闭其他窗口的实时预览或退出占用端口的程序后重试。"
            )
        # Unity 命令行参数：显式像素尺寸 + 刷新率，-popupwindow 以窗口模式而非
        # 独占全屏运行，便于后续把窗口挪出屏幕、保持后台渲染。
        process = subprocess.Popen(
            [str(viewer), "-screen-width", str(window_width),
             "-screen-height", str(window_height),
             "-screen-refresh-rate", str(RECORD_FPS), "-popupwindow"],
            cwd=majdata_home,
        )
        try:
            deadline = time.monotonic() + 90
            protocol: str | None = None
            # 兼容两代接口：每轮先试旧 HTTP，再试新版 WebSocket 端口。
            while time.monotonic() < deadline:
                move_windows_offscreen(process.pid)
                if process.poll() is not None:
                    raise RuntimeError(f"MajdataView 提前退出，退出码 {process.returncode}")
                if http_ready():
                    protocol = "http"
                    break
                if not legacy_http_only and majdatax_ws_ready():
                    protocol = "websocket"
                    break
                time.sleep(1)
            if protocol is None:
                raise TimeoutError("MajdataView 控制服务在 90 秒内未就绪")

            protocol_label = (
                "MajdataView HTTP (localhost:8013)"
                if protocol == "http"
                else "MajdataViewX WebSocket (127.0.0.1:8083/majdata)"
            )
            print(f"  [{song_dir.name}] 控制接口: {protocol_label}")

            print(
                f"  [{song_dir.name}] 正在以 {window_width}x{window_height} "
                f"{RECORD_FPS} FPS 录制 {difficulty_name(difficulty)}..."
            )
            # 旧接口分支：桥接器把谱面转 JSON、prepare_audio 混键音出 out.wav，
            # 再以 HTTP 提交；新接口分支：谱面文本随 WebSocket 请求直接下发，
            # 键音由录制端自行混入，只需等素材加载完成即可启动播放。
            if protocol == "http":
                json_path = convert_maidata(
                    majdata_home, song_dir, difficulty, output_path=work_dir / "majdata.json"
                )
                prepare_audio(majdata_home, song_dir, work_dir, chart_json=json_path)
                post_record(json_path)
            else:
                post_record_majdatax(song_dir, difficulty, work_dir, pv_path)
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if video_is_complete(ffprobe, raw_output):
                    if not video_has_picture(ffmpeg, raw_output):
                        raise RuntimeError("录制结果为纯黑画面")
                    close_explorer_window_for_path(work_dir)
                    if keep_original:
                        # 成片导出在任务私有目录中接收录像。跨卷时仅复制原片。
                        if raw_output.stat().st_dev == output.parent.stat().st_dev:
                            raw_output.replace(output)
                        else:
                            shutil.copyfile(raw_output, output)
                    else:
                        crop_recorded_preview(ffmpeg, raw_output, output)
                    print(f"  [{song_dir.name}] 已生成 {output.relative_to(song_dir)}")
                    return output
                if on_frame is not None:
                    frame = _recorded_frames(work_dir)
                    if frame:
                        on_frame(frame)
                if process.poll() is not None:
                    raise RuntimeError(f"MajdataView 录制中退出，退出码 {process.returncode}")
                time.sleep(2)
            raise TimeoutError(f"录制超过 {timeout} 秒")
        finally:
            stop_process_tree(process)


def available_chart_difficulties(song_dir: Path) -> list[int]:
    """从实际解析到的谱面难度中选择默认录制目标，缺失文件时返回空列表。"""
    maidata = song_dir / "maidata.txt"
    if not maidata.exists():
        return []
    return default_target_difficulties(parse_maidata(str(maidata)).charts)


def main():
    """解析批量录制参数并逐曲处理，保留单曲失败信息后继续剩余任务。"""
    parser = argparse.ArgumentParser(description="使用 MajdataView 从 maidata.txt 生成谱面预览视频")
    parser.add_argument("-i", "--input", default=None, help="歌曲根目录")
    parser.add_argument("-d", "--dir", default=None, help="只处理指定曲目目录")
    parser.add_argument("-diff", "--difficulty", type=int, default=None,
                        help="难度 ID；不指定则默认只处理 MASTER/Re:MASTER")
    parser.add_argument("-f", "--force", action="store_true", help="覆盖已有预览视频")
    parser.add_argument("--timeout", type=int, default=900, help="单曲录制超时秒数")
    args = parser.parse_args()

    if args.difficulty is not None and not 1 <= args.difficulty <= 7:
        parser.error("difficulty 必须在 1 到 7 之间")
    majdata_home = require_majdata_view()
    require_ffprobe()

    base = Path(args.input).resolve() if args.input else ROOT
    songs = [song.path for song in discover_song_folders(base, args.dir)]
    if not songs:
        print("未找到 maidata.txt", file=sys.stderr)
        return 1

    difficulty_label = (difficulty_name(args.difficulty)
                        if args.difficulty is not None else "默认 MASTER/Re:MASTER")
    print(f"发现 {len(songs)} 首歌曲, {difficulty_label}")

    failures = 0
    for song_dir in songs:
        difficulties = ([args.difficulty] if args.difficulty is not None
                        else available_chart_difficulties(song_dir))
        if not difficulties:
            print(f"  [{song_dir.name}] 未发现可录制的谱面难度", file=sys.stderr)
            failures += 1
            continue
        for difficulty in difficulties:
            try:
                record_preview(majdata_home, song_dir, difficulty, args.force, args.timeout)
            except Exception as exc:
                failures += 1
                print(
                    f"  [{song_dir.name}] {difficulty_name(difficulty)} 失败: {exc}",
                    file=sys.stderr,
                )
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
