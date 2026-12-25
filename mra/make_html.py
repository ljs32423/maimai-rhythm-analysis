#!/usr/bin/env python3
"""
maimai 节奏解析网页生成器
=============================
生成包含谱面预览视频 + Arcaea 风格分段 SVG 节奏条的 HTML 页面。

布局: 上方谱面视频 / 下方 GPU 合成滚动的分段 SVG
同步: PV 是主时钟，offset 由 align_audio.py 生成；单调时钟连续驱动 SVG 位移

主流程:
  main() 收集歌曲与目标难度 → 逐曲调用 generate_html()；页面主体是函数内拼出的
  一整段 Python f-string HTML 模板，模板中 CSS/JS 的字面花括号必须写成双花括号，
  单花括号只用于嵌入已算好的数值/URL；生成完成后在同目录补写本地服务启动器。

与其他模块的关系:
  - simai_parser: 解析 maidata.txt（含变速 BPM 时间线）与音符时长；
  - visualize: 计算节奏事件，提供 SVG 像素常量与分段渲染 render_strip_svg_segments；
  - difficulty: 统一新/旧目录布局下的 HTML、预览视频、分段、offset 等路径约定；
  - meter / sweeps: 提供拍号小节线与人工扫键标记，参与状态栏与滚动内容；
  - build_cache: 基于内容指纹的增量缓存，避免输入未变时重复生成；
  - align_audio.py（外部工具）: 产出 offset 文本，驱动 PV 与节奏条同步。

关键约定/公式:
  - 页面与可视化输出共用 SVG 源像素坐标。外层按轨道高度等比缩放，
    内层使用源像素滚动。BPM 与播放倍速只改变滚速。
  - 时间线一律使用“谱面时间”（不含 offset）；浏览器侧统一扣除视频偏移与
    手动毫秒延迟后再驱动滚动与状态栏。
  - PLAYER_RENDERER_VERSION 参与缓存指纹与 HTML 属性，播放器逻辑升级时递增。

用法:
  python make_html.py                          # 批量所有歌曲
  python make_html.py -d "WiPE OUT MEMORIES"   # 单曲
  python make_html.py -diff 4 -f               # 指定难度+强制
"""
import argparse
import html
import json
import math
import os
import re
import sys
from pathlib import Path
from urllib.parse import quote

from .simai_parser import parse_maidata, time_to_beat
from .meter import load_meter_map
from .strip_sizing import HEIGHT_RATIO, MAX_BASE_HEIGHT
from .visualize import (compute_rhythm_events, PX_PER_BEAT, PAD_X,
                        AnalysisContext,
                        NOTE_AREA_H, LABEL_GAP, LABEL_AREA_H, NOTE_CY,
                        NOTE_OUTER_DIAMETER, SEGMENT_BEATS,
                        STRIP_SEGMENT_BLEED_PX, STRIP_SEGMENT_MARKER,
                        render_strip_svg_segments)
from .difficulty import (DIFFICULTY_NAMES, analysis_html_path, default_target_difficulties,
                         difficulty_file_stem, find_preview_video,
                         legacy_difficulty_path,
                         meter_file_path,
                         offset_file_path, preview_video_candidates,
                         strip_segment_base_path, strip_svg_path,
                         sweep_source_path)
from .song_library import PROJECT_ROOT, find_song_dirs
from .sweeps import apply_sweep_marks
from .build_cache import (BuildCache, file_fingerprint, fingerprint_digest,
                          media_fingerprint)

# 静态首帧的基准比例。交互页面加载后按窗口尺寸重新计算。
SVG_SCALE = 1.8
# 播放器渲染器版本：写入 HTML 的 data-renderer-version 属性并计入缓存指纹。
# 前端播放/滚动/分段拼接逻辑有结构性变化时手动递增，使旧页面与旧缓存一并失效。
PLAYER_RENDERER_VERSION = 21


# 生成页面旁的本地服务器脚本：根目录覆盖同难度的 HTML 与媒体输出目录。
# 支持单个 HTTP 字节区间和 HEAD，让浏览器按需读取/跳转 MP4；Range 请求取消
# 视为正常情况。仅监听回环地址，端口自动分配，空闲一段时间后自行关闭。
ANALYSIS_SERVER_SCRIPT = r'''#!/usr/bin/env python3
"""为生成的分析页启动临时本地服务，支持视频按字节区间读取并在空闲后退出。"""
from __future__ import annotations

import time
import webbrowser
import os
import re
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parent
SERVE_ROOT = SCRIPT_DIR.parent
IDLE_TIMEOUT_SECONDS = int(os.environ.get("MRA_ANALYSIS_IDLE_TIMEOUT", 30 * 60))
last_activity = time.monotonic()


class AnalysisHandler(SimpleHTTPRequestHandler):
    """在标准静态文件服务上补充单区间 Range 与活动时间统计。"""

    def __init__(self, *args, **kwargs):
        """以难度输出目录为根，同时提供页面及其相对路径引用的媒体资源。"""
        super().__init__(*args, directory=str(SERVE_ROOT), **kwargs)

    def _touch(self):
        """记录最近一次请求的单调时钟时间，不受系统时间调整影响。"""
        global last_activity
        last_activity = time.monotonic()

    def _send_range(self, head_only=False):
        """处理浏览器的单个 bytes 区间，返回是否已自行发送响应。

        无 Range 或目标不是文件时交给标准处理器；区间格式无效或越界时
        返回 416。head_only 发送同样的响应头但不读取文件正文。
        """
        range_header = self.headers.get("Range")
        if not range_header:
            return False
        path = Path(self.translate_path(self.path))
        if not path.is_file():
            return False
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
        if not match:
            self.send_error(416, "Invalid byte range")
            return True
        size = path.stat().st_size
        start_text, end_text = match.groups()
        # 支持 bytes=N-M、bytes=N- 和末尾 bytes=-N；结束位置为包含端点。
        if not start_text:
            length = int(end_text or 0)
            start = max(0, size - length)
            end = size - 1
        else:
            start = int(start_text)
            end = min(size - 1, int(end_text)) if end_text else size - 1
        if start >= size or start > end:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.end_headers()
            return True
        length = end - start + 1
        # 206 的长度必须对应当前区间，Content-Range 还需要给出整个文件大小，
        # 浏览器据此定位 MP4 索引、决定后续预读范围并处理拖动进度条。
        self.send_response(206)
        self.send_header("Content-Type", self.guess_type(str(path)))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(length))
        self.end_headers()
        if head_only:
            return True
        with path.open("rb") as source:
            # 每次最多读取 1 MiB，避免播放大视频时把整个请求区间载入内存。
            source.seek(start)
            remaining = length
            while remaining:
                chunk = source.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError,
                        ConnectionAbortedError):
                    # 浏览器跳转或改变预读窗口时会取消旧请求，这类连接中断
                    # 无需重试，新的 Range 请求会负责继续读取。
                    break
                remaining -= len(chunk)
        return True

    def do_GET(self):
        """更新空闲计时，优先处理区间请求，其余请求沿用标准静态文件逻辑。"""
        self._touch()
        if not self._send_range():
            super().do_GET()

    def do_HEAD(self):
        """提供与 GET 对应的元数据响应，不发送正文。"""
        self._touch()
        if not self._send_range(head_only=True):
            super().do_HEAD()

    def log_message(self, _format, *args):
        """省略常规访问日志，后台启动器无需控制台输出。"""
        pass


# 端口 0 由系统选择可用端口；线程服务允许页面、SVG 和媒体请求并行进行。
server = ThreadingHTTPServer(("127.0.0.1", 0), AnalysisHandler)
server.daemon_threads = True
server.timeout = 1
port = server.server_address[1]
url = f"http://127.0.0.1:{port}/html/analysis.html"
if os.environ.get("MRA_ANALYSIS_NO_BROWSER") == "1":
    print(url, flush=True)
else:
    webbrowser.open(url, new=2)
try:
    # handle_request 最多阻塞一秒，使空闲退出条件能定期重检；活动时间
    # 在请求开始时更新，媒体传输线程不额外延长空闲期限。
    while time.monotonic() - last_activity < IDLE_TIMEOUT_SECONDS:
        server.handle_request()
finally:
    server.server_close()
'''


# Windows 启动器依次尝试 pythonw、pyw、python，优先避免出现控制台窗口。
# 此模板按 ASCII 写出，因此中文使用说明保留在 Python 注释和页面中。
ANALYSIS_LAUNCHER_CMD = r'''@echo off
setlocal
set "SERVER_SCRIPT=%~dp0_open_analysis_server.py"

where pythonw.exe >nul 2>&1
if errorlevel 1 goto try_pyw
start "" pythonw.exe "%SERVER_SCRIPT%"
exit /b 0

:try_pyw
where pyw.exe >nul 2>&1
if errorlevel 1 goto try_python
start "" pyw.exe -3 "%SERVER_SCRIPT%"
exit /b 0

:try_python
where python.exe >nul 2>&1
if errorlevel 1 goto no_python
start "maimai rhythm analysis" /min python.exe "%SERVER_SCRIPT%"
exit /b 0

:no_python
echo Python was not found. Install Python or add it to PATH.
pause
exit /b 1
'''


def write_analysis_launcher(html_dir: Path) -> tuple[Path, Path]:
    """在 HTML 输出目录旁落盘本地服务脚本与 Windows 启动器，返回 (启动器, 服务脚本)。

    “打开分析页面.cmd”供用户双击：按 pythonw/pyw/python 的顺序拉起
    _open_analysis_server.py，为离线预览提供支持字节区间读取的本地 HTTP 服务。
    """
    server_path = html_dir / "_open_analysis_server.py"
    launcher_path = html_dir / "打开分析页面.cmd"
    # 服务脚本含中文注释与 UTF-8 源码，须按 utf-8 写并统一 LF 行尾；.cmd 是批处理
    # 文件且模板本身只含 ASCII，故按 ascii 写并强制 CRLF，避免代码页差异致乱码。
    server_path.write_text(ANALYSIS_SERVER_SCRIPT, encoding="utf-8", newline="\n")
    launcher_path.write_text(ANALYSIS_LAUNCHER_CMD, encoding="ascii", newline="\r\n")
    return launcher_path, server_path


def build_timing_segments(chart):
    """把 BPM 时间线转成前端分段表，每项包含谱面秒数、累计拍数和该段 BPM。

    参数 chart: 已解析的 Chart 对象，读取其 bpm_timeline（(秒, BPM) 变奏区间表）。
    返回: 按时间升序的 dict 列表 [{'time', 'bpm', 'beat'}]，序列化进页面后，
    前端播放器按当前谱面时间定位所处的 BPM 区间。

    时间和拍数保留九位小数；浏览器只需寻找当前区间，再按该区间 BPM
    做线性换算，避免用整曲固定 BPM 导致变速谱面的滚动累计误差。
    """
    timeline = chart.bpm_timeline
    return [
        {
            'beat': round(time_to_beat(time_sec, timeline), 9),
            'bpm': bpm,
            'time': round(time_sec, 9),
        }
        for time_sec, bpm in timeline
    ]


def _html_input_fingerprint(
    song_dir: str | Path,
    difficulty: int,
    requested_offset: float = 0.0,
) -> str:
    """汇总播放器版本、参数、谱面及媒体依赖，判断 HTML 是否需要重新生成。

    参数: song_dir 歌曲目录；difficulty 难度 id；requested_offset 命令行偏移（秒）。
    返回: 输入集合的内容指纹摘要。maidata/扫键/拍号/偏移/整条 SVG 取文件内容
    指纹，预览视频取媒体指纹（可容忍仅文件时间戳变化），渲染器版本、SVG_SCALE
    等布局常量直接拼入摘要；任一项变化都会得到不同指纹。

    分段列表本身也进入指纹，因此新增、删除或修复分段图片会使页面缓存失效。
    """
    song_root = Path(song_dir)
    segment_dir = strip_segment_base_path(song_root, difficulty).parent
    segments = {
        path.name: file_fingerprint(path)
        for path in sorted(segment_dir.glob("strip_seg_*.svg"))
    }
    preview_name = find_preview_video(str(song_root), difficulty)
    preview = song_root / preview_name if preview_name else None
    modern_offset = offset_file_path(song_root, difficulty)
    legacy_offset = legacy_difficulty_path(song_root, difficulty, "_offset.txt")
    offset = modern_offset if modern_offset.is_file() else legacy_offset
    return fingerprint_digest({
        "renderer_version": PLAYER_RENDERER_VERSION,
        "difficulty": int(difficulty),
        "requested_offset": round(float(requested_offset), 9),
        "svg_scale": SVG_SCALE,
        "segment_bleed_px": STRIP_SEGMENT_BLEED_PX,
        "segment_marker": STRIP_SEGMENT_MARKER,
        "maidata": file_fingerprint(song_root / "maidata.txt"),
        "sweep": file_fingerprint(sweep_source_path(song_root, difficulty)),
        "meter": file_fingerprint(meter_file_path(song_root, difficulty)),
        "offset": file_fingerprint(offset),
        "strip_svg": file_fingerprint(strip_svg_path(song_root, difficulty)),
        "segments": segments,
        "preview": media_fingerprint(preview or song_root / "track.mp3"),
        "artwork": sorted(path.name for path in song_root.iterdir()
                          if path.name.lower() in ("bg.png", "bg.jpg", "bg.jpeg", "cover.png", "cover.jpg")),
    })


def generate_html(song_dir, song_id, diff_id=5, offset=0.0, *,
                  analysis: AnalysisContext | None = None,
                  force: bool = False):
    """生成指定难度的播放页面及启动器，成功时返回 HTML 路径字符串。

    参数:
      song_dir / song_id: 歌曲目录路径与展示用标识；diff_id: 目标难度 id（默认 5）。
      offset: 秒；非零值覆盖自动对齐文件，零值表示优先读取对齐文件内容。
      analysis: 复用同难度的解析、节奏事件与扫键结果，避免批量时重复解析；
      force: True 时跳过增量缓存强制重建。
    返回: 生成的 HTML 路径字符串；输入缺失、难度不存在或谱面无音符时返回 None。

    流程: 先按输入指纹检查增量缓存，命中即直接返回旧路径；否则准备兼容新旧
    目录布局的预览视频、SVG/分段与 offset/拍号资源（分段缺失时在此补建），
    把几何尺寸与时间线数据嵌入页面模板写盘并补写本地启动器，最后以最终指纹
    更新缓存——过程中的分段补建会改变输入集合，必须记录补建后的结果。
    """
    song_root = Path(song_dir)
    out_path = analysis_html_path(song_root, diff_id)
    build_cache = BuildCache(song_root, diff_id)
    # 增量构建：输入指纹一致且目标 HTML 已存在即视为命中，直接复用旧产物；
    # force=True 时跳过该判断，强制按当前输入重新生成。
    initial_fingerprint = _html_input_fingerprint(song_root, diff_id, offset)
    if not force and build_cache.matches(
        "analysis_html", initial_fingerprint, [out_path],
    ):
        return str(out_path)
    html_dir = out_path.parent
    html_dir.mkdir(parents=True, exist_ok=True)

    def asset_url(path: str | Path) -> str:
        """生成相对 HTML 的 URL，编码中文、空格等字符并统一路径分隔符。"""
        rel = os.path.relpath(Path(path), html_dir).replace(os.sep, '/')
        return quote(rel, safe='/')

    maidata = os.path.join(song_dir, 'maidata.txt')
    diff_name = DIFFICULTY_NAMES.get(diff_id, diff_id)
    file_stem = difficulty_file_stem(diff_id)
    found_pv_name = find_preview_video(song_dir, diff_id)
    pv_candidates = preview_video_candidates(diff_id)
    # 视频源候选：实际找到的预览文件排最前，再按扩展名候选补齐成 <source> 备选
    # 列表；dict.fromkeys 在保序的同时去重。pv_name 取首个可用者，仅用于文案提示。
    pv_rel_names = list(dict.fromkeys(([found_pv_name] if found_pv_name else []) + pv_candidates))
    pv_name = found_pv_name or pv_candidates[0]
    pv_paths = [song_root / name for name in pv_rel_names]
    # 节奏条 SVG 同样兼容新旧布局：新路径缺失时回退到旧式命名（难度词干 +
    # _strip.svg）；svg_name 供无分段方案里 object 标签的 data 直接引用整图。
    svg_path = strip_svg_path(song_root, diff_id)
    legacy_svg_path = legacy_difficulty_path(song_root, diff_id, '_strip.svg')
    if not svg_path.exists() and legacy_svg_path.exists():
        svg_path = legacy_svg_path
    svg_name = asset_url(svg_path)

    # 新目录优先、旧目录兼容；调用方显式给出的非零偏移具有最高优先级。
    offset_file = offset_file_path(song_root, diff_id)
    legacy_offset_file = legacy_difficulty_path(song_root, diff_id, '_offset.txt')
    if not offset_file.exists() and legacy_offset_file.exists():
        offset_file = legacy_offset_file
    # 自动对齐：offset_file 存放带符号秒数的文本；读取失败或文件缺失时静默保留
    # 请求值——自动对齐只是可选校准，不应阻断页面生成。
    if not math.isfinite(offset):
        raise ValueError(f'无效的音频偏移: {offset!r}')
    auto_offset = offset
    if offset == 0.0 and os.path.exists(offset_file):
        try:
            with open(offset_file, 'r', encoding='utf-8-sig') as f:
                detected_offset = float(f.read().strip())
            if math.isfinite(detected_offset):
                auto_offset = detected_offset
                print(f'  [{song_id}] 自动对齐 offset={auto_offset:+.3f}s')
        except (OSError, ValueError):
            pass

    if not os.path.exists(maidata):
        print(f'  [{song_id}] 无 maidata.txt')
        return
    if not os.path.exists(svg_path):
        print(
            f'  [{song_id}] 无 '
            f'{svg_path.relative_to(song_root) if svg_path.is_relative_to(song_root) else svg_path}, '
            '请先运行 visualize.py -f',
        )
        return

    song = analysis.song if analysis is not None else parse_maidata(maidata)
    if diff_id not in song.charts:
        print(f'  [{song_id}] 无难度 {diff_name}')
        return
    ch = song.charts[diff_id]
    if not ch.notes:
        return
    rhythm_events = (
        analysis.events if analysis is not None
        else compute_rhythm_events(ch)
    )
    sweep_result = (
        analysis.sweep_result if analysis is not None
        else apply_sweep_marks(rhythm_events, song_root, diff_id)
    )
    if sweep_result.created:
        print(f'  [{song_id}] 已迁移旧扫键标记到 {sweep_result.path.name}')
    for warning in sweep_result.warnings:
        print(f'  [{song_id}] 扫键标记警告: {warning}')

    # BPM 显示范围：变速谱取全程最小与最大 BPM 组成区间；时间线为空时退回曲目
    # 主 BPM，保证恒定 BPM 谱面只显示单一数值。
    bpm = song.bpm
    bpm_values = [value for _, value in ch.bpm_timeline] or [bpm]
    bpm_min, bpm_max = min(bpm_values), max(bpm_values)
    bpm_range = (f'{bpm_min:g}' if math.isclose(bpm_min, bpm_max)
                 else f'{bpm_min:g} – {bpm_max:g}')
    # 谱面时长按最后一个音符（含长条收尾）的结束时刻计算，用于 m:ss 显示、进度条
    # 上限与总拍数；last_note_start_beat 用于判断终点是否恰好落在某个音符上。
    chart_duration = max((note.time_sec + note.duration_sec for note in ch.notes), default=0.0)
    duration_text = f'{int(chart_duration // 60)}:{int(chart_duration % 60):02d}'
    total_beats = time_to_beat(chart_duration, ch.bpm_timeline)
    last_note_start_beat = max(
        (time_to_beat(note.time_sec, ch.bpm_timeline) for note in ch.notes),
        default=0.0,
    )
    meter_map = load_meter_map(song_root, diff_id, total_beats)
    # 若最后一个音符恰好位于谱面终点，保留终点上的小节编号；否则终点
    # 只作为前一小节的结束边界，避免状态栏出现额外空小节。
    measure_boundaries = meter_map.numbered_boundaries(
        total_beats,
        include_end=math.isclose(
            last_note_start_beat, total_beats, rel_tol=0.0, abs_tol=1e-6,
        ),
    )
    # 供状态栏显示拍号变化的精简表（仅变化节点）；谱面没有任何拍号信息时
    # meter_map 会以默认 4/4 补全，此处再兜底一段，保证前端始终有可显示值。
    meter_sections = [
        {"start_beat": section["start_beat"], "signature": section["signature"]}
        for section in meter_map.signature_sections()
    ]
    if not meter_sections:
        meter_sections = [{"start_beat": 0.0, "signature": "4/4"}]

    # 所有时间线都使用谱面时间；播放器稍后统一扣除视频偏移和手动毫秒延迟。
    timings_js = build_timing_segments(ch)
    if not timings_js:
        timings_js.append({'beat': 0, 'bpm': bpm, 'time': 0})
    # 初始显示拍：在 [起点-16 拍, 首个时间点] 内取最后一条小节线，使页面从完整
    # 小节边界开始展示而非落在半小节上；无候选时兜底 0.0，-16 只是向前搜索上限。
    start_candidates = meter_map.boundaries(-16.0, timings_js[0]['beat'])
    start_display_beat = start_candidates[-1] if start_candidates else 0.0
    if float(start_display_beat).is_integer():
        start_display_beat = int(start_display_beat)

    # 按扩展名映射 MIME 交给 <source>；未知/缺失后缀一律按 mp4 处理，浏览器会
    # 依序尝试各候选源直至找到可解码的格式。
    mime_types = {'.mp4': 'video/mp4', '.webm': 'video/webm', '.mkv': 'video/x-matroska'}
    video_sources_js = [
        {
            'src': asset_url(path),
            'type': mime_types.get(path.suffix.lower(), 'video/mp4'),
        }
        for path in pv_paths
    ]

    # 没有预览视频时直接使用音频时钟。音频元素不会等待视频帧回调。
    media_element = '<video id="pv" preload="metadata" playsinline></video>'
    if not found_pv_name and (song_root / "track.mp3").is_file():
        pv_name = "track.mp3"
        video_sources_js = [{"src": asset_url(song_root / pv_name), "type": "audio/mpeg"}]
        auto_offset = offset or song.first_offset
        media_element = '<audio id="pv" preload="metadata"></audio>'
        for name in ("bg.png", "bg.jpg", "bg.jpeg", "cover.png", "cover.jpg"):
            if (song_root / name).is_file():
                media_element += f'<img alt="" class="jacket" src="{asset_url(song_root / name)}">'
                break
        else:
            media_element += '<div class="audio-title">' + html.escape(song.title or song_id) + '</div>'

    # 将超长 SVG 切成较短的独立图片。分段保留全局位置，前端只平移父合成层；
    # 仅当前播放位置附近的分段需要挂载/解码，其余源文件可在后台预取缓存。
    # 只读整条 SVG 的头部以解析画布宽度：宽度决定单行容纳的拍数与理论分段数；
    # 头部读不到 width 属性时兜底 30000px 让流程继续（后续完整性校验会纠正）。
    with open(svg_path, 'r', encoding='utf-8') as f:
        svg_head = f.read(500)
    width_match = re.search(r'width="([0-9.]+)"', svg_head)
    svg_w = int(math.ceil(float(width_match.group(1)))) if width_match else 30000
    svg_h = NOTE_AREA_H + LABEL_GAP + LABEL_AREA_H
    segment_width = SEGMENT_BEATS * PX_PER_BEAT
    row_beats = max(0.0, (svg_w - PAD_X * 2) / PX_PER_BEAT)
    expected_segment_count = (
        max(1, int(math.ceil(row_beats / SEGMENT_BEATS)))
        if row_beats > 0 else 0
    )

    def find_segments(directory, pattern):
        """按文件名提取编号并数值排序，避免目录枚举顺序影响图片拼接。"""
        if not directory.is_dir():
            return []
        found = []
        for name in os.listdir(directory):
            match = pattern.match(name)
            if match:
                found.append((int(match.group(1)), name))
        found.sort()
        return found

    # 分段文件有两代命名：新布局统一 strip_seg_NNN.svg，旧布局为难度词干后接
    # _strip_seg_NNN.svg（存放在歌曲根目录）。两个正则都捕获三位序号，供数值
    # 排序与完整性检查使用。
    modern_segment_dir = strip_segment_base_path(song_root, diff_id).parent
    modern_segment_re = re.compile(r'^strip_seg_([0-9]{3})[.]svg$')
    legacy_segment_re = re.compile(
        rf'^{re.escape(file_stem)}_strip_seg_([0-9]{{3}})[.]svg$'
    )

    def segments_are_complete(found):
        """要求编号从零连续覆盖全长，并通过首段标记确认包含防缝出血区。"""
        if [index for index, _name in found] != list(
            range(expected_segment_count)
        ):
            return False
        if not found:
            return True
        # 旧格式分段没有内容出血，拼接处会出现亮缝：按标记识别并重建。
        try:
            with open(segment_dir / found[0][1], 'r', encoding='utf-8') as f:
                head = f.read(400)
        except OSError:
            return False
        return STRIP_SEGMENT_MARKER in head

    # 优先取新目录分段；数量/编号不连续或缺防缝标记时回落歌曲根目录按旧命名
    # 查找，二者都不可用时进入下方“现场重建分段”分支。
    segment_dir = modern_segment_dir
    found_segments = find_segments(segment_dir, modern_segment_re)
    if not segments_are_complete(found_segments):
        segment_dir = song_root
        found_segments = find_segments(segment_dir, legacy_segment_re)

    if not segments_are_complete(found_segments):
        segment_dir = modern_segment_dir
        segment_base = strip_segment_base_path(song_root, diff_id)
        try:
            segment_base.parent.mkdir(parents=True, exist_ok=True)
            render_strip_svg_segments(
                rhythm_events,
                row_beats,
                song.bpm,
                ch,
                str(segment_base),
                meter_map=meter_map,
            )
            found_segments = find_segments(segment_dir, modern_segment_re)
            if segments_are_complete(found_segments):
                print(
                    f'  [{song_id}] 已生成 {len(found_segments)} 个高性能分段 SVG'
                )
        except Exception as exc:
            print(f'  [{song_id}] 分段 SVG 生成失败，将使用完整 SVG: {exc}')

    # 汇总分段清单（segments_js）：每项给出分段的文件 URL 与源像素区间 x/width。
    # 第 0 段从左侧 padding 起，其余段起点为 PAD_X + index*分段宽；绘制区间再向
    # 两侧扩展出血像素，抵消缩放与抗锯齿造成的拼接亮缝。
    segments_js = []
    if segments_are_complete(found_segments):
        last_position = len(found_segments) - 1
        for position, (index, name) in enumerate(found_segments):
            if index == 0:
                nominal_x = 0
                nominal_end = min(svg_w, PAD_X + segment_width)
            else:
                nominal_x = PAD_X + index * segment_width
                nominal_end = min(svg_w, PAD_X + (index + 1) * segment_width)
            x = max(
                0,
                nominal_x - (STRIP_SEGMENT_BLEED_PX if position else 0),
            )
            end = min(
                svg_w,
                nominal_end + (
                    STRIP_SEGMENT_BLEED_PX if position < last_position else 0
                ),
            )
            width = max(1, end - x)
            # 相邻片段的绘制区域少量重叠，抵消缩放和抗锯齿造成的亮缝；
            # x/width 仍是未乘 SVG_SCALE 的源坐标，交给页面统一缩放。
            segments_js.append({
                'src': asset_url(segment_dir / name),
                'x': round(x, 3),
                'width': round(width, 3),
            })

    # 有可用分段时 object 不含 data 且 hidden，由前端 JS 按 segments_js 动态挂载
    # 分段图片；无分段时降级为引用整张 SVG 的常规 object，二者共用同一滚动层。
    if segments_js:
        scrolling_svg_html = (
            f'<object class="scrolling-svg" id="svgScroll" '
            f'type="image/svg+xml" width="{svg_w}" height="{svg_h}" '
            f'hidden></object>'
        )
    else:
        scrolling_svg_html = (
            f'<object class="scrolling-svg" id="svgScroll" '
            f'data="{svg_name}" type="image/svg+xml" '
            f'width="{svg_w}" height="{svg_h}"></object>'
        )

    # 首帧的滚动单位为 PX_PER_BEAT * SVG_SCALE，脚本启动后更新尺寸。
    # 五边形、三层错位阴影与播放标记沿用可视化 SVG 的相对几何并按屏幕高度等比
    # 外推（宽高比 173.2/130.8、错位 7.2/18.0 来自原设计比例）；标记圈直径取
    # 判定圈外径加 2px 边框，并按 NOTE_CY 判定行垂直居中。
    rhythm_height = int(math.ceil(svg_h * SVG_SCALE))
    pentagon_width = int(round(rhythm_height * (173.2 / 130.8)))
    marker_size = int(round((NOTE_OUTER_DIAMETER + 2) * SVG_SCALE))
    marker_top = round(NOTE_CY * SVG_SCALE - marker_size / 2, 1)

    # 这是 Python f-string 模板：JS/CSS 的字面花括号必须写成双花括号，
    # 单花括号只用于嵌入已准备好的 Python 值。修改模板时需同时检查两种语法。
    html_content = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{html.escape(song.title)} — 节奏解析</title>
<style>
/* 几何变量由 Python 与 SVG 尺寸一起生成，判定圆、标签和滚动内容共用比例。 */
:root {{
    --rhythm-height: {rhythm_height}px;
    --strip-scale: {SVG_SCALE};
    --label-top: {NOTE_AREA_H * SVG_SCALE}px;
    --play-position: 16.8%;
    --marker-size: {marker_size}px;
    --marker-top: {marker_top}px;
    --pentagon-width: {pentagon_width}px;
}}
* {{ box-sizing: border-box; }}
body {{
    margin: 0; overflow: hidden; min-height: 100vh;
    background: #000;
    font-family: 'Microsoft YaHei', sans-serif;
    display: flex; flex-direction: column;
    color: #f5f5f7; user-select: none;
}}
/* 视频区 */
.video-area {{
    --preview-inset: clamp(4px, 0.5vw, 8px);
    --info-inset: clamp(24px, 4vw, 56px);
    --info-width: clamp(430px, 34vw, 820px);
    --info-padding: clamp(24px, 2.2vw, 44px);
    /* 两栏共用同一偏移。圆盘占满预览栏宽时，左侧没有多余空间。 */
    --preview-width: calc(100vw - var(--preview-inset) - var(--info-width) - var(--info-inset));
    --free-width: max(0px, var(--preview-width) - (100vh - var(--rhythm-height)));
    --left-gap: calc(var(--preview-inset) + var(--free-width) / 2);
    --right-gap: calc(var(--info-inset) + var(--info-padding));
    right: clamp(0px, (var(--left-gap) - var(--right-gap)) / 2, 3vw);
    position: relative; width: 100vw; height: calc(100vh - var(--rhythm-height));
    min-height: 0;
    padding-left: var(--preview-inset);
    padding-right: var(--info-inset);
    background: #000;
    display: grid; grid-template-columns: minmax(0, 1fr) var(--info-width);
    overflow: hidden;
}}
.video-area::before {{
    content: ''; position: absolute; inset: 0; z-index: 0; pointer-events: none;
    background: #000;
}}
.video-pane {{
    position: relative; z-index: 1; min-width: 0; min-height: 0; overflow: hidden;
    display: flex; align-items: center; justify-content: center;
    background: #000;
}}
.video-crop {{
    position: relative;
    width: min(100%, calc(100vh - var(--rhythm-height)));
    aspect-ratio: 1 / 1;
    overflow: hidden;
    background: #000;
    flex: 0 0 auto;
}}
.audio-title {{
    display: grid; height: 100%; place-items: center; padding: 12%;
    text-align: center; font-size: clamp(24px, 3vw, 60px); overflow-wrap: anywhere;
}}
.video-crop .jacket {{ width: 100%; height: 100%; object-fit: contain; }}
.video-crop video {{
    position: absolute;
    inset: 0;
    display: block;
    width: 100%;
    height: 100%;
    /* 宽屏预览按短边取中心正方形，仅裁剪画面，保留完整判定圈。 */
    object-fit: cover;
    object-position: center center;
    clip-path: circle(50% at 50% 50%);
    transform: none;
}}
.info-pane {{
    position: relative; z-index: 1; min-width: 0; min-height: 0;
    display: flex; flex-direction: column; justify-content: center;
    padding: var(--info-padding);
    background: transparent;
}}
.song-meta {{
    padding: 0 0 18px; min-width: 0;
    border-bottom: 1px solid rgba(255,255,255,0.11);
}}
.song-meta-body {{ display: flex; flex-direction: column; gap: 7px; min-width: 0; }}
.song-title {{
    font-size: clamp(23px, 2vw, 36px); font-weight: 800; line-height: 1.15;
    letter-spacing: 0;
    overflow-wrap: anywhere;
}}
.song-difficulty {{
    color: rgba(206, 211, 225, 0.82); font-size: 13px; font-weight: 700;
    letter-spacing: 0.04em;
}}
.chart-details {{
    display: grid; grid-template-columns: repeat(2, minmax(0, 1fr));
    column-gap: 22px; margin-top: 12px;
}}
.detail-item {{
    min-width: 0; padding: 9px 0;
    border-bottom: 1px solid rgba(255,255,255,0.075);
}}
.detail-item span {{
    display: block; margin-bottom: 3px; color: rgba(151,157,177,0.76);
    font-size: 10px; font-weight: 700; letter-spacing: 0.08em;
}}
.detail-item strong {{
    display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    color: rgba(241,243,249,0.94); font-size: 13px; font-weight: 700;
}}
.video-empty {{
    position: absolute; inset: 0; display: flex; flex-direction: column;
    align-items: center; justify-content: center;
    color: #858791; text-align: center; font-size: 14px;
}}
.video-empty[hidden] {{ display: none; }}
.video-empty strong {{ display: block; color: #d3d4da; margin-bottom: 5px; font-size: 16px; }}
.video-preload-status {{
    position: absolute; inset: 0; z-index: 2;
    display: flex; flex-direction: column; align-items: center; justify-content: center;
    gap: 7px; pointer-events: none;
    color: rgba(223, 230, 244, 0.9); text-align: center;
    background: #000;
}}
.video-preload-status[hidden] {{ display: none; }}
.video-preload-status strong {{ font-size: 15px; }}
.video-preload-status span {{
    color: rgba(155, 206, 238, 0.9);
    font-family: Consolas, monospace; font-size: 11px;
    font-variant-numeric: tabular-nums;
}}
.local-file-warning {{
    position: fixed; top: 12px; left: 50%; transform: translateX(-50%);
    z-index: 100; max-width: min(92vw, 720px); padding: 9px 14px;
    border: 1px solid rgba(255, 193, 7, 0.72); border-radius: 9px;
    color: #fff4cc; background: rgba(46, 35, 3, 0.94);
    box-shadow: 0 6px 24px rgba(0,0,0,0.35);
    font-size: 12px; font-weight: 700; text-align: center;
}}
.local-file-warning[hidden] {{ display: none; }}

/* Arcaea 风格节奏条区 */
.rhythm-container {{
    position: relative; width: 100vw; height: var(--rhythm-height);
    flex: 0 0 var(--rhythm-height);
    overflow: hidden;
    background:
        linear-gradient(to bottom,
            #0a0a14 0,
            #0a0a14 var(--label-top),
            #fff var(--label-top));
    border-top: none;
    box-shadow: none;
}}
.rhythm-container::before {{
    content: '';
    position: absolute; inset: 0;
    display: none;
    background: none;
    pointer-events: none;
    z-index: 0;
}}
.svg-container {{
    position: absolute; inset: 0;
    width: 100%; height: 100%;
    overflow: hidden;
    z-index: 1;
    contain: strict;
}}
/* 外层负责缩放，内层负责以 SVG 像素平移；分离两层能避免位移重复乘缩放值。 */
.scrolling-stage {{
    position: absolute; top: 0; left: 0;
    width: {svg_w}px; height: {svg_h}px;
    transform: scale(var(--strip-scale));
    transform-origin: top left;
    contain: layout paint style;
}}
.virtual-strip,
.scrolling-svg {{
    position: absolute; top: 0; left: 0;
    width: {svg_w}px; height: {svg_h}px;
    transform: translate3d(0, 0, 0);
    will-change: transform;
    contain: layout paint style;
    backface-visibility: hidden;
    z-index: 1;
}}
.virtual-strip {{
    isolation: isolate;
}}
.svg-segment {{
    position: absolute; top: 0;
    height: {svg_h}px;
    display: block;
    max-width: none;
    pointer-events: none;
    user-select: none;
    image-rendering: auto;
    backface-visibility: hidden;
    /* 分段通过父层 transform 从数万像素外平移进视口。Chromium 的
       content-visibility:auto 偶尔会继续把已经移入视口的分段当成离屏
       内容，导致节奏条只有播放标记而没有音符；这里必须保持正常绘制。 */
}}
.left-pentagon {{
    position: absolute; top: 0; width: var(--pentagon-width); height: var(--rhythm-height);
    clip-path: polygon(0% 0%, 87.5% 0%, 100% 50%, 87.5% 100%, 0% 100%);
    pointer-events: none;
}}
.play-marker {{
    position: absolute; left: calc(var(--play-position) - (var(--marker-size) / 2)); top: var(--marker-top);
    width: var(--marker-size); height: var(--marker-size); border: clamp(1px, calc(var(--marker-size) * .08), 2px) solid #fff; border-radius: 50%;
    z-index: 9; box-shadow: 0 0 0 1px rgba(0,0,0,0.72);
    pointer-events: none;
}}
.bpm-readout {{
    position: absolute;
    left: 0;
    top: 50%;
    transform: translateY(-50%);
    width: calc(var(--pentagon-width) * .86);
    text-align: center; color: #fff;
    font-family: 'Noto Sans ExtraCondensed', 'Consolas', sans-serif;
    z-index: 6;
    pointer-events: none;
}}
.bpm-readout span {{
    display: block; font-size: 11px; line-height: 1; font-weight: 800;
    letter-spacing: 0.18em; color: rgba(255,255,255,0.92);
}}
.bpm-readout strong {{
    display: block; margin-top: 5px; line-height: 0.95; font-weight: 700;
    font-size: min(42px, calc(var(--pentagon-width) * var(--number-ratio, .26)));
    font-variant-numeric: tabular-nums;
}}

/* 控制面板 */
.controls {{
    z-index: 10; width: min(100%, 720px);
    margin-top: clamp(14px, 1.4vw, 24px);
    font-size: 12px; display: flex; gap: 10px; align-items: center; flex-wrap: wrap;
    padding: 11px 12px;
    border-radius: 14px;
    background: rgba(7,9,17,0.62);
    border: 1px solid rgba(126, 136, 170, 0.14);
    backdrop-filter: blur(8px);
    box-shadow: 0 12px 30px rgba(0,0,0,0.22);
}}
.control-buttons {{
    display: flex; gap: 4px; align-items: center; flex: 0 0 auto;
}}
.measure-status {{
    --status-number-size: 14px;
    display: flex; align-items: baseline; gap: 4px; flex: 0 0 auto;
    min-width: 82px; height: 28px; padding: 4px 10px;
    border-radius: 999px;
    color: rgba(226,229,240,0.9);
    background: linear-gradient(135deg, rgba(108,92,231,0.22), rgba(79,195,247,0.12));
    border: 1px solid rgba(145,132,255,0.32);
    box-shadow: inset 0 1px 0 rgba(255,255,255,0.05), 0 3px 12px rgba(0,0,0,0.16);
    font-size: 9px; font-weight: 700; white-space: nowrap;
}}
.measure-status strong {{
    color: #fff; font-family: Consolas, monospace; font-size: var(--status-number-size);
    line-height: 1; font-variant-numeric: tabular-nums;
}}
.measure-status em {{
    color: rgba(191,195,211,0.68); font-family: Consolas, monospace;
    font-size: var(--status-number-size); line-height: 1;
    font-style: normal; font-variant-numeric: tabular-nums;
}}
.meter-status {{
    --status-number-size: 14px;
    display: flex; align-items: baseline; gap: 5px; flex: 0 0 auto;
    min-width: 68px; height: 28px; padding: 4px 10px;
    border-radius: 999px;
    color: rgba(226,229,240,0.9);
    background: linear-gradient(135deg, rgba(0,184,148,0.2), rgba(79,195,247,0.1));
    border: 1px solid rgba(85,215,184,0.28);
    box-shadow: inset 0 1px 0 rgba(255,255,255,0.05), 0 3px 12px rgba(0,0,0,0.16);
    font-size: 9px; font-weight: 700; white-space: nowrap;
}}
.meter-status strong {{
    color: #fff; font-family: Consolas, monospace; font-size: var(--status-number-size);
    line-height: 1; font-variant-numeric: tabular-nums;
}}
.speed-delay-group {{
    display: flex; gap: 10px; align-items: center; flex: 0 0 auto;
}}
.controls button {{
    background: rgba(20,22,34,0.72); color: rgba(235, 237, 244, 0.96); border: 1px solid rgba(110, 116, 140, 0.32); border-radius: 999px;
    width: 26px; height: 26px; padding: 0; cursor: pointer; font-size: 11px; transition: all 0.18s ease;
    box-shadow: 0 2px 8px rgba(0,0,0,0.18);
}}
.controls button:hover {{ background: rgba(42, 44, 62, 0.9); border-color: rgba(120, 124, 144, 0.72); }}
.controls button:disabled {{ opacity: 0.35; cursor: default; }}
.controls input[type=range] {{ width: 100px; }}
.controls input[type=range] {{
    appearance: none; height: 2px; border-radius: 999px;
    background: rgba(108, 112, 132, 0.32); outline: none;
}}
.controls input[type=range]::-webkit-slider-thumb {{
    appearance: none; width: 12px; height: 12px; border-radius: 50%;
    background: #f5f5f7; border: 1px solid #11131a; cursor: pointer;
    box-shadow: 0 0 0 2px rgba(0,0,0,0.18);
}}
.controls input[type=range]::-moz-range-thumb {{
    width: 12px; height: 12px; border-radius: 50%;
    background: #f5f5f7; border: 1px solid #11131a; cursor: pointer;
    box-shadow: 0 0 0 2px rgba(0,0,0,0.18);
}}
.controls input[type=range]::-moz-range-track {{
    height: 2px; border-radius: 999px; background: rgba(108, 112, 132, 0.32);
}}
.seek-wrap {{
    display: flex; align-items: center; gap: 8px; position: relative;
    min-width: 0; flex: 1 1 250px;
    padding: 4px 8px;
    border-radius: 999px;
    background: rgba(20,22,34,0.42);
    border: 1px solid rgba(102, 106, 126, 0.22);
    box-shadow: inset 0 1px 0 rgba(255,255,255,0.02), 0 1px 6px rgba(0,0,0,0.14);
    backdrop-filter: blur(2px);
    transition: background 0.18s ease, border-color 0.18s ease, box-shadow 0.18s ease;
}}
.speed-wrap {{
    display: flex; align-items: center; gap: 6px;
    padding: 4px 8px;
    border-radius: 999px;
    background: rgba(20,22,34,0.42);
    border: 1px solid rgba(102, 106, 126, 0.22);
    box-shadow: inset 0 1px 0 rgba(255,255,255,0.02), 0 1px 6px rgba(0,0,0,0.14);
    backdrop-filter: blur(2px);
    transition: background 0.18s ease, border-color 0.18s ease, box-shadow 0.18s ease;
}}
.speed-wrap:hover {{
    background: rgba(14,14,24,0.64);
    border-color: rgba(92, 96, 116, 0.5);
    box-shadow: 0 3px 12px rgba(0,0,0,0.24);
}}
.speed-label {{
    color: rgba(214, 217, 227, 0.92);
    font-size: 10px;
    font-weight: 700;
    white-space: nowrap;
}}
.speed-wrap input[type=range] {{
    width: 74px; min-width: 74px;
    --speed-progress: 42.8571428571%;
    background: linear-gradient(to right, #ff8a65 0%, #ff8a65 var(--speed-progress), rgba(108, 112, 132, 0.32) var(--speed-progress), rgba(108, 112, 132, 0.32) 100%);
}}
.speed-wrap:hover input[type=range] {{
    height: 6px;
}}
.speed-val {{
    color: rgba(214, 217, 227, 0.95); background: rgba(8,10,18,0.68);
    width: 58px; height: 24px; padding: 2px 5px; text-align: center;
    font-family: Consolas, monospace; font-size: 10px; font-weight: 700;
    border: 1px solid rgba(110,116,140,0.42); border-radius: 6px; outline: none;
    appearance: textfield;
}}
.speed-val:focus {{ border-color: #ff8a65; box-shadow: 0 0 0 2px rgba(255,138,101,0.14); }}
.speed-val::-webkit-inner-spin-button {{ opacity: 1; }}
.delay-wrap {{
    display: flex; align-items: center; gap: 6px;
    padding: 4px 8px;
    border-radius: 999px;
    background: rgba(20,22,34,0.42);
    border: 1px solid rgba(102, 106, 126, 0.22);
    box-shadow: inset 0 1px 0 rgba(255,255,255,0.02), 0 1px 6px rgba(0,0,0,0.14);
    backdrop-filter: blur(2px);
    transition: background 0.18s ease, border-color 0.18s ease, box-shadow 0.18s ease;
}}
.delay-wrap:hover {{
    background: rgba(14,14,24,0.64);
    border-color: rgba(92, 96, 116, 0.5);
    box-shadow: 0 3px 12px rgba(0,0,0,0.24);
}}
.delay-label {{
    color: rgba(214, 217, 227, 0.92);
    font-size: 10px;
    font-weight: 700;
    white-space: nowrap;
}}
.delay-wrap input[type=range] {{
    width: 64px; min-width: 64px;
    --delay-fill-start: 50%; --delay-fill-end: 50%;
    background: linear-gradient(to right,
        rgba(108, 112, 132, 0.32) 0%,
        rgba(108, 112, 132, 0.32) var(--delay-fill-start),
        #4dd0e1 var(--delay-fill-start),
        #4dd0e1 var(--delay-fill-end),
        rgba(108, 112, 132, 0.32) var(--delay-fill-end));
}}
.delay-wrap:hover input[type=range] {{
    height: 6px;
}}
.delay-val {{
    color: rgba(214, 217, 227, 0.95); background: rgba(8,10,18,0.68);
    width: 56px; height: 24px; padding: 2px 5px; text-align: center;
    font-family: Consolas, monospace; font-size: 10px; font-weight: 700;
    border: 1px solid rgba(110,116,140,0.42); border-radius: 6px; outline: none;
    appearance: textfield;
}}
.delay-val:focus {{ border-color: #4dd0e1; box-shadow: 0 0 0 2px rgba(77,208,225,0.14); }}
.delay-val::-webkit-inner-spin-button {{ opacity: 1; }}
.delay-unit {{
    color: rgba(214, 217, 227, 0.7);
    font-size: 10px; font-weight: 700; white-space: nowrap;
}}
.seek-wrap input[type=range] {{
    width: auto; min-width: 80px; flex: 1 1 auto;
    --seek-progress: 0%;
    background: linear-gradient(to right, #4fc3f7 0%, #4fc3f7 var(--seek-progress), rgba(108, 112, 132, 0.32) var(--seek-progress), rgba(108, 112, 132, 0.32) 100%);
    transition: height 0.15s ease;
}}
.seek-wrap:hover,
.seek-wrap.seeking {{
    background: rgba(14,14,24,0.64);
    border-color: rgba(92, 96, 116, 0.5);
    box-shadow: 0 3px 12px rgba(0,0,0,0.24);
}}
.seek-wrap:hover input[type=range],
.seek-wrap.seeking input[type=range] {{
    height: 6px;
}}
.seek-wrap:hover input[type=range]::-webkit-slider-thumb,
.seek-wrap.seeking input[type=range]::-webkit-slider-thumb {{
    transform: scale(1.08);
}}
.seek-wrap:hover input[type=range]::-moz-range-thumb,
.seek-wrap.seeking input[type=range]::-moz-range-thumb {{
    transform: scale(1.08);
}}
.seek-tip {{
    position: absolute; left: 0; bottom: calc(100% + 8px);
    padding: 3px 7px; border-radius: 6px;
    background: rgba(16,16,28,0.96); border: 1px solid #333;
    color: #f5f5f7; font-family: Consolas, monospace; font-size: 11px;
    white-space: nowrap; pointer-events: none; opacity: 0;
    transform: translateX(-50%);
    transition: opacity 0.12s ease;
}}
.seek-wrap:hover .seek-tip,
.seek-wrap.seeking .seek-tip {{
    opacity: 1;
}}
.time-val {{
    color: rgba(214, 217, 227, 0.9); min-width: 92px; flex: 0 0 92px; text-align: center;
    font-family: Consolas, monospace; font-size: 10px; font-weight: 700;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
}}
@media (max-width: 1400px) {{
    .speed-delay-group {{ width: 100%; flex: 1 1 100%; gap: 6px; }}
    .speed-wrap,
    .delay-wrap {{ min-width: 0; flex: 1 1 0; padding-left: 6px; padding-right: 6px; }}
    .speed-wrap input[type=range],
    .delay-wrap input[type=range] {{ width: 36px; min-width: 36px; flex: 1 1 36px; }}
    .speed-val {{ width: 50px; }}
    .delay-val {{ width: 48px; }}
}}
@media (max-width: 700px), (max-height: 620px) {{
    :root {{ --play-position: 20%; }}
    .video-area {{ --info-padding: 18px; }}
    .info-pane {{ justify-content: safe center; overflow-y: auto; }}
    .song-meta {{ padding-bottom: 12px; }}
    .song-title {{ font-size: 18px; }}
    .song-difficulty {{ font-size: 11px; }}
    .chart-details {{ margin-top: 8px; column-gap: 12px; }}
    .detail-item {{ padding: 5px 0; }}
    .bpm-readout span {{ font-size: 8px; }}
    .bpm-readout strong {{ margin-top: 4px; }}
    .controls {{ gap: 5px; padding: 7px 8px; }}
    .control-buttons {{ gap: 4px; }}
    .controls button {{ width: 24px; height: 24px; }}
    .measure-status {{ min-width: 72px; height: 26px; padding: 3px 8px; }}
    .measure-status {{ --status-number-size: 13px; }}
    .meter-status {{ min-width: 62px; height: 26px; padding: 3px 8px; }}
    .meter-status {{ --status-number-size: 13px; }}
    .seek-wrap {{ flex-basis: 190px; padding: 2px 6px; }}
    .seek-wrap input[type=range] {{ min-width: 70px; }}
    .speed-wrap {{ padding: 2px 6px; gap: 5px; }}
    .speed-wrap input[type=range] {{ width: 62px; min-width: 62px; }}
    .delay-wrap {{ padding: 2px 6px; gap: 5px; }}
    .delay-wrap input[type=range] {{ width: 62px; min-width: 62px; }}
    .time-val {{ min-width: 86px; flex-basis: 86px; font-size: 9px; }}
}}
/* 窄屏将信息移到预览下方，圆形直径取预览栏的短边。 */
@media (max-width: 700px) and (min-height: 540px), (max-width: 500px) {{
    .video-area {{
        right: 0;
        grid-template-columns: minmax(0, 1fr);
        grid-template-rows: minmax(140px, 1fr) max-content;
        padding-inline: 8px;
        overflow-y: auto;
    }}
    .video-pane {{ container-type: size; }}
    .video-crop {{ width: min(100%, 100cqh); }}
    .info-pane {{ padding: 10px 0; }}
    .speed-delay-group input[type=range] {{ min-width: 0; }}
}}
</style>
</head>
<body data-renderer-version="{PLAYER_RENDERER_VERSION}">

<div class="local-file-warning" id="localFileWarning" hidden>
    当前通过本地文件打开，浏览器可能阻止视频预加载。建议关闭本页并双击同目录的“打开分析页面.cmd”。
</div>

<div class="video-area">
    <div class="video-pane">
        <div class="video-crop">
            {media_element}
            <div class="video-preload-status" id="videoPreloadStatus">
                <strong>正在准备播放器</strong>
                <span id="videoPreloadProgress">正在读取媒体信息…</span>
            </div>
        </div>
        <div class="video-empty" id="videoEmpty">
            <strong>播放文件不可用</strong>{html.escape(pv_name)}
        </div>
    </div>
    <div class="info-pane">
        <div class="song-meta">
            <div class="song-meta-body">
                <div class="song-title">{html.escape(song.title)}</div>
                <div class="song-difficulty">{html.escape(str(diff_name))} · Lv.{ch.level}</div>
            </div>
        </div>
        <div class="chart-details">
            <div class="detail-item"><span>艺术家</span><strong>{html.escape(song.artist or '—')}</strong></div>
            <div class="detail-item"><span>谱师</span><strong>{html.escape(ch.designer or '—')}</strong></div>
            <div class="detail-item"><span>BPM 范围</span><strong>{bpm_range}</strong></div>
            <div class="detail-item"><span>谱面时长</span><strong>{duration_text}</strong></div>
            <div class="detail-item"><span>分类</span><strong>{html.escape(song.genre or '—')}</strong></div>
            <div class="detail-item"><span>版本</span><strong>{html.escape(song.version or '—')}</strong></div>
        </div>
        <div class="controls">
            <div class="control-buttons">
                <button id="btnPlay" title="播放" aria-label="播放" disabled>&#9654;</button>
                <button id="btnRewind" title="回到开头" aria-label="回到开头" disabled>&#8634;</button>
            </div>
            <div class="measure-status" title="当前小节">
                <span>小节</span><strong id="measureNumber">1</strong><em>/ {len(measure_boundaries)}</em>
            </div>
            <div class="meter-status" title="当前拍号">
                <span>拍号</span><strong id="meterSignature">{html.escape(meter_sections[0]['signature'])}</strong>
            </div>
            <div class="seek-wrap">
                <input type="range" id="seekSlider" min="0" max="1" step="0.001" value="0" disabled>
                <span class="seek-tip" id="seekTip">0:00</span>
                <span class="time-val" id="timeVal">0:00 / 0:00</span>
            </div>
            <div class="speed-delay-group">
                <div class="speed-wrap">
                    <span class="speed-label">倍速</span>
                    <input type="range" id="speedSlider" min="0.25" max="2.00" step="0.01" value="1.00" disabled>
                    <input type="number" class="speed-val" id="speedInput" min="0.25" max="2.00" step="0.01" value="1.00" inputmode="decimal" aria-label="播放倍速" disabled>
                </div>
                <div class="delay-wrap">
                    <span class="delay-label">延迟</span>
                    <input type="range" id="delaySlider" min="-1000" max="1000" step="1" value="0" disabled>
                    <input type="number" class="delay-val" id="delayInput" min="-1000" max="1000" step="1" value="0" inputmode="numeric" aria-label="微调延迟 毫秒" disabled>
                    <span class="delay-unit">ms</span>
                </div>
            </div>
        </div>
    </div>
</div>

<div class="rhythm-container">
    <div class="svg-container">
        <div class="scrolling-stage">
            <div class="virtual-strip" id="virtualStrip"
                 aria-hidden="true"></div>
            {scrolling_svg_html}
        </div>
    </div>
    <div class="left-pentagon" style="background-color: #282828; z-index: 2; left: 0;"></div>
    <div class="left-pentagon" style="background-color: #ffffff; z-index: 3; left: calc(var(--pentagon-width) * -.042);"></div>
    <div class="left-pentagon" style="background-color: #282828; z-index: 4; left: calc(var(--pentagon-width) * -.104);"></div>
    <div class="bpm-readout">
        <span>BPM</span>
        <strong id="bpmNumber">{bpm:g}</strong>
    </div>
    <div class="play-marker" aria-hidden="true"></div>
</div>

<script type="text/plain" id="disabledStripVideoPlayer">
// 保留的双视频播放器实现：text/plain 使本段不执行，实际入口是下方分段 SVG 脚本。
// 此方案以有声 PV 为主时钟，另一路无声节奏条视频仅跟随其谱面时间。
window.__RHYTHM_PLAYER_ERRORS__ = [];
window.addEventListener('error', (event) => {{
    window.__RHYTHM_PLAYER_ERRORS__.push({{
        message: event.message,
        line: event.lineno,
        column: event.colno,
    }});
}});
// ===== 参数 =====
const PX_PER_BEAT = {PX_PER_BEAT};
const PAD_X = {PAD_X};
const SVG_SCALE = {SVG_SCALE};
const BPM = {bpm};
const timings = {json.dumps(timings_js)};
const MEASURE_BOUNDARIES = {json.dumps(measure_boundaries)};
const METER_SECTIONS = {json.dumps(meter_sections, ensure_ascii=False)};
const VIDEO_OFFSET = {auto_offset};
const START_DISPLAY_BEAT = {start_display_beat};

// ===== DOM =====
const btnPlay = document.getElementById('btnPlay');
const btnRewind = document.getElementById('btnRewind');
const seekSlider = document.getElementById('seekSlider');
const seekTip = document.getElementById('seekTip');
const timeVal = document.getElementById('timeVal');
const speedSlider = document.getElementById('speedSlider');
const speedInput = document.getElementById('speedInput');
const delaySlider = document.getElementById('delaySlider');
const delayInput = document.getElementById('delayInput');
const pv = document.getElementById('pv');
const stripVideo = document.getElementById('stripVideo');
const stripVideoEmpty = document.getElementById('stripVideoEmpty');
const videoEmpty = document.getElementById('videoEmpty');
const localFileWarning = document.getElementById('localFileWarning');
const bpmNumber = document.getElementById('bpmNumber');
const measureNumber = document.getElementById('measureNumber');
const meterSignature = document.getElementById('meterSignature');
const seekWrap = document.querySelector('.seek-wrap');
let isPlaying = false;
let videoReady = false;
let pvReady = false;
let stripReady = false;
let isSeeking = false;
let delayMs = 0;
let basePlaybackRate = 1;
let syncLoopId = null;
let syncLoopUsesVideoFrames = false;
let stripPlayRequested = false;
let stripFrameCallbackId = null;
let latestStripFrameTime = null;
let lastVisualDrift = 0;
let lastRateCorrectionAt = 0;
let stripRateCorrection = 0;
let resumeAfterStripBuffer = false;
let resumeAfterSeek = false;
let lastBpm = null;
let lastMeasureNumber = null;
let lastMeterSignature = null;
let lastTimeText = null;
let lastSeekPercent = null;
let seekRectCache = null;
let timingIndex = 0;
let lastSeekUiTime = null;
let lastStatusUiUpdate = 0;
const STATUS_UI_INTERVAL_MS = 100;
const STRIP_RATE_UPDATE_INTERVAL_MS = 250;
const STRIP_SYNC_DEADBAND = 1 / 120;
const STRIP_SYNC_SETTLE_SECONDS = 2.5;
const STRIP_MAX_RATE_CORRECTION = 0.02;
const STRIP_RATE_SMOOTHING = 0.45;
if (window.location.protocol === 'file:') localFileWarning.hidden = false;

// ===== 视频时间 → beat + 当前 BPM =====
function findTimingSegment(chartT) {{
    // 正常播放优先命中当前 BPM 段；跨段或跳转时二分查找最后一个不晚于目标的起点。
    if (chartT <= timings[0].time) {{
        timingIndex = 0;
        return timings[0];
    }}
    const next = timings[timingIndex + 1];
    if (chartT >= timings[timingIndex].time && (!next || chartT < next.time)) {{
        return timings[timingIndex];
    }}
    let lo = 0;
    let hi = timings.length - 1;
    while (lo <= hi) {{
        const mid = (lo + hi) >> 1;
        if (timings[mid].time <= chartT) lo = mid + 1;
        else hi = mid - 1;
    }}
    timingIndex = Math.max(0, hi);
    return timings[timingIndex];
}}

function videoTimeToState(videoT) {{
    // 秒级自动偏移加毫秒级手动延迟；正延迟让相同视频时刻显示更早的谱面位置。
    const chartT = videoT - VIDEO_OFFSET - delayMs / 1000;
    if (chartT <= timings[0].time) {{
        return {{ beat: START_DISPLAY_BEAT, bpm: timings[0].bpm }};
    }}
    const segment = findTimingSegment(chartT);
    return {{
        beat: segment.beat + (chartT - segment.time) * segment.bpm / 60,
        bpm: segment.bpm,
    }};
}}

function findMeasureNumber(beat) {{
    let lo = 0;
    let hi = MEASURE_BOUNDARIES.length;
    while (lo < hi) {{
        const mid = (lo + hi) >> 1;
        if (MEASURE_BOUNDARIES[mid] <= beat + 1e-6) lo = mid + 1;
        else hi = mid;
    }}
    return Math.max(1, Math.min(MEASURE_BOUNDARIES.length, lo));
}}

function findMeterSignature(beat) {{
    let lo = 0;
    let hi = METER_SECTIONS.length;
    while (lo < hi) {{
        const mid = (lo + hi) >> 1;
        if (METER_SECTIONS[mid].start_beat <= beat + 1e-6) lo = mid + 1;
        else hi = mid;
    }}
    return METER_SECTIONS[Math.max(0, lo - 1)].signature;
}}

window.__RHYTHM_ANALYSIS__ = {{
    timings, MEASURE_BOUNDARIES, METER_SECTIONS,
    videoTimeToState, findMeasureNumber, findMeterSignature,
}};

function formatBpm(value) {{
    return Number.isInteger(value) ? String(value) : value.toFixed(2).replace(/[.]?0+$/, '');
}}

function formatClock(seconds) {{
    if (!Number.isFinite(seconds) || seconds < 0) return '0:00';
    const totalSeconds = Math.floor(seconds);
    const minutes = Math.floor(totalSeconds / 60);
    const remain = totalSeconds % 60;
    return minutes + ':' + String(remain).padStart(2, '0');
}}

function updateSeekProgress(progress) {{
    const pct = Math.max(0, Math.min(1, progress));
    const percent = Math.round(pct * 1000) / 10 + '%';
    if (percent !== lastSeekPercent) {{
        seekSlider.style.setProperty('--seek-progress', percent);
        lastSeekPercent = percent;
    }}
}}

function updateSpeedUi(value) {{
    const clamped = Math.max(0.25, Math.min(2.0, value));
    const progress = (clamped - 0.25) / 1.75;
    speedSlider.style.setProperty('--speed-progress', progress * 100 + '%');
    speedSlider.value = clamped.toFixed(2);
    if (document.activeElement !== speedInput) speedInput.value = clamped.toFixed(2);
}}

function setVideoAvailable(available) {{
    videoReady = Boolean(available);
    btnPlay.disabled = !videoReady;
    btnRewind.disabled = !videoReady;
    seekSlider.disabled = !videoReady;
    speedSlider.disabled = !videoReady;
    speedInput.disabled = !videoReady;
    delaySlider.disabled = !videoReady;
    delayInput.disabled = !videoReady;
}}

function setPlaybackRate(value) {{
    const parsed = Number.parseFloat(value);
    if (!Number.isFinite(parsed)) return;
    const rate = Math.max(0.25, Math.min(2.0, Math.round(parsed * 100) / 100));
    basePlaybackRate = rate;
    pv.playbackRate = rate;
    stripVideo.playbackRate = rate;
    stripRateCorrection = 0;
    lastRateCorrectionAt = 0;
    updateSpeedUi(rate);
}}

function updateDelayUi(value) {{
    const clamped = Math.max(-1000, Math.min(1000, Math.round(value)));
    const pct = (clamped + 1000) / 2000 * 100;
    let fillStart, fillEnd;
    if (clamped >= 0) {{ fillStart = 50; fillEnd = pct; }}
    else {{ fillStart = pct; fillEnd = 50; }}
    delaySlider.style.setProperty('--delay-fill-start', fillStart + '%');
    delaySlider.style.setProperty('--delay-fill-end', fillEnd + '%');
    delaySlider.value = clamped;
    if (document.activeElement !== delayInput) delayInput.value = clamped;
}}

function setDelay(value) {{
    const parsed = Number.parseFloat(value);
    if (!Number.isFinite(parsed)) return;
    const clamped = Math.max(-1000, Math.min(1000, Math.round(parsed)));
    delayMs = clamped;
    updateDelayUi(clamped);
    syncStripToVideo(pv.currentTime, true);
    renderStatus(pv.currentTime, true);
}}

function updateSeekTip(progress) {{
    const duration = Number.isFinite(pv.duration) ? pv.duration : 0;
    const clamped = Math.max(0, Math.min(1, progress));
    seekTip.textContent = formatClock(clamped * duration);
    seekTip.style.left = clamped * 100 + '%';
}}

function syncSeekUi(current, force = false) {{
    const duration = Number.isFinite(pv.duration) ? pv.duration : 0;
    const progress = videoReady && duration > 0 ? current / duration : 0;
    const shouldUpdateProgress = force || isSeeking || lastSeekUiTime === null || Math.abs(current - lastSeekUiTime) >= 0.1;
    if (shouldUpdateProgress) {{
        if (!isSeeking) seekSlider.value = progress;
        updateSeekProgress(isSeeking ? parseFloat(seekSlider.value) || 0 : progress);
        lastSeekUiTime = current;
    }}
    const timeText = formatClock(current) + ' / ' + formatClock(duration);
    if (timeText !== lastTimeText) {{
        timeVal.textContent = timeText;
        lastTimeText = timeText;
    }}
}}

function updateStatusUi(videoT, state, force = false) {{
    if (state.bpm !== lastBpm) {{
        lastBpm = state.bpm;
        bpmNumber.textContent = formatBpm(state.bpm);
    }}
    const currentMeasure = findMeasureNumber(state.beat);
    if (currentMeasure !== lastMeasureNumber) {{
        lastMeasureNumber = currentMeasure;
        measureNumber.textContent = String(currentMeasure);
    }}
    const currentMeter = findMeterSignature(state.beat);
    if (currentMeter !== lastMeterSignature) {{
        lastMeterSignature = currentMeter;
        meterSignature.textContent = currentMeter;
    }}
    syncSeekUi(videoT, force);
}}

// ===== 播放控制（PV 主时钟 + 节奏条柔和同步） =====
function stripTimeForVideo(videoT) {{
    return Math.max(0, videoT - VIDEO_OFFSET - delayMs / 1000);
}}

function renderStatus(videoT, force = false) {{
    const safeTime = Number.isFinite(videoT) ? videoT : 0;
    updateStatusUi(safeTime, videoTimeToState(safeTime), force);
}}

function clampStripTime(value) {{
    const duration = Number.isFinite(stripVideo.duration) ? stripVideo.duration : value;
    return Math.max(0, Math.min(value, Math.max(0, duration - 0.001)));
}}

function requestStripPlay() {{
    if (!isPlaying || !stripReady || stripPlayRequested || !stripVideo.paused) return;
    stripPlayRequested = true;
    stripVideo.play().catch((error) => {{
        console.warn('strip video play:', error);
    }}).finally(() => {{
        stripPlayRequested = false;
    }});
}}

function resetStripRateController() {{
    stripRateCorrection = 0;
    lastRateCorrectionAt = 0;
    lastVisualDrift = 0;
    stripVideo.playbackRate = basePlaybackRate;
}}

function observeStripFrame(_now, metadata) {{
    if (Number.isFinite(metadata.mediaTime)) {{
        latestStripFrameTime = metadata.mediaTime;
    }}
    stripFrameCallbackId = stripVideo.requestVideoFrameCallback(observeStripFrame);
}}

function startStripFrameObserver() {{
    if (
        stripFrameCallbackId === null
        && 'requestVideoFrameCallback' in stripVideo
    ) {{
        stripFrameCallbackId = stripVideo.requestVideoFrameCallback(
            observeStripFrame,
        );
    }}
}}

function syncStripToVideo(videoT, force = false, timestamp = performance.now()) {{
    // 开场负谱面时间保持首帧；主动跳转用硬定位，连续播放仅小幅调速修正相位。
    if (!stripReady || !Number.isFinite(videoT)) return;
    const rawStripTime = videoT - VIDEO_OFFSET - delayMs / 1000;
    const desired = clampStripTime(Math.max(0, rawStripTime));
    if (rawStripTime < 0) {{
        if (!stripVideo.paused) stripVideo.pause();
        resetStripRateController();
        if (
            force
            && Math.abs(stripVideo.currentTime - desired) > STRIP_SYNC_DEADBAND
        ) {{
            stripVideo.currentTime = desired;
        }}
        return;
    }}

    if (force) {{
        const drift = desired - stripVideo.currentTime;
        if (Math.abs(drift) > STRIP_SYNC_DEADBAND) {{
            stripVideo.currentTime = desired;
        }}
        latestStripFrameTime = null;
        resetStripRateController();
        return;
    }}

    if (isPlaying) requestStripPlay();
    if (
        stripVideo.paused
        || timestamp - lastRateCorrectionAt < STRIP_RATE_UPDATE_INTERVAL_MS
    ) {{
        return;
    }}

    // 优先测量已经呈现的节奏条帧，避免将解码时钟抖动误认为可见画面的偏移。
    const presentedStripTime = Number.isFinite(latestStripFrameTime)
        ? latestStripFrameTime
        : stripVideo.currentTime;
    const drift = desired - presentedStripTime;
    lastVisualDrift = drift;
    let targetCorrection = 0;
    // 死区为一帧，误差按预期收敛时间换算成速度修正；限幅再平滑，抑制速度跳变。
    if (Math.abs(drift) > STRIP_SYNC_DEADBAND) {{
        targetCorrection = Math.max(
            -STRIP_MAX_RATE_CORRECTION,
            Math.min(
                STRIP_MAX_RATE_CORRECTION,
                drift / STRIP_SYNC_SETTLE_SECONDS
                / Math.max(0.25, basePlaybackRate),
            ),
        );
    }}
    stripRateCorrection += (
        targetCorrection - stripRateCorrection
    ) * STRIP_RATE_SMOOTHING;
    if (
        targetCorrection === 0
        && Math.abs(stripRateCorrection) < 0.00025
    ) {{
        stripRateCorrection = 0;
    }}
    const correctedRate = basePlaybackRate * (1 + stripRateCorrection);
    if (Math.abs(stripVideo.playbackRate - correctedRate) >= 0.00025) {{
        stripVideo.playbackRate = correctedRate;
    }}
    lastRateCorrectionAt = timestamp;
}}

function stopSyncLoop() {{
    if (syncLoopId !== null) {{
        if (
            syncLoopUsesVideoFrames
            && 'cancelVideoFrameCallback' in pv
        ) {{
            pv.cancelVideoFrameCallback(syncLoopId);
        }} else {{
            cancelAnimationFrame(syncLoopId);
        }}
    }}
    syncLoopId = null;
    syncLoopUsesVideoFrames = false;
}}

function scheduleSyncLoop() {{
    // 使用实际视频呈现帧回调；不支持时以屏幕刷新回调兼容运行。
    if (!isPlaying || syncLoopId !== null) return;
    if ('requestVideoFrameCallback' in pv) {{
        syncLoopUsesVideoFrames = true;
        syncLoopId = pv.requestVideoFrameCallback(syncLoop);
    }} else {{
        syncLoopUsesVideoFrames = false;
        syncLoopId = requestAnimationFrame(syncLoop);
    }}
}}

function syncLoop(timestamp, metadata = null) {{
    syncLoopId = null;
    if (!isPlaying) {{
        return;
    }}
    const videoT = (
        metadata && Number.isFinite(metadata.mediaTime)
    ) ? metadata.mediaTime : (
        Number.isFinite(pv.currentTime) ? pv.currentTime : 0
    );
    syncStripToVideo(videoT, false, timestamp);
    if (timestamp - lastStatusUiUpdate >= STATUS_UI_INTERVAL_MS) {{
        renderStatus(videoT);
        lastStatusUiUpdate = timestamp;
    }}
    scheduleSyncLoop();
}}

function startSyncLoop() {{
    scheduleSyncLoop();
}}

function play() {{
    if (isPlaying || !videoReady) return;
    isPlaying = true;
    btnPlay.textContent = 'Ⅱ';
    btnPlay.title = '暂停';
    btnPlay.setAttribute('aria-label', '暂停');
    pv.muted = false;
    syncStripToVideo(pv.currentTime, true);
    // 两个解码器的启动延迟不同：先启动有声 PV，再由 playing 事件启动
    // 节奏条，避免无声音轨提前滚动。
    pv.play().then(() => {{
        if (!isPlaying) return;
        startSyncLoop();
    }}).catch((error) => {{
        console.warn('preview video play:', error);
        pause();
    }});
}}

function pause() {{
    isPlaying = false;
    resumeAfterStripBuffer = false;
    resumeAfterSeek = false;
    btnPlay.textContent = '▶';
    btnPlay.title = '播放';
    btnPlay.setAttribute('aria-label', '播放');
    stopSyncLoop();
    pv.pause();
    stripVideo.pause();
    resetStripRateController();
    syncStripToVideo(pv.currentTime, true);
    renderStatus(pv.currentTime, true);
}}

function seekTo(time) {{
    if (!videoReady || !Number.isFinite(time)) return;
    const duration = Number.isFinite(pv.duration) ? pv.duration : time;
    const target = Math.max(0, Math.min(duration, time));
    pv.currentTime = target;
    syncStripToVideo(target, true);
    renderStatus(target, true);
}}

function rewind() {{
    pause();
    seekTo(0);
}}

function pauseForStripBuffering() {{
    if (!isPlaying || resumeAfterStripBuffer) return;
    resumeAfterStripBuffer = true;
    stopSyncLoop();
    pv.pause();
    stripVideo.pause();
    resetStripRateController();
}}

function resumeFromStripBuffering() {{
    if (!resumeAfterStripBuffer || !isPlaying || isSeeking) return;
    resumeAfterStripBuffer = false;
    syncStripToVideo(pv.currentTime, true);
    pv.play().then(() => {{
        if (isPlaying) startSyncLoop();
    }}).catch((error) => {{
        console.warn('resume after strip buffering:', error);
        pause();
    }});
}}

btnPlay.addEventListener('click', () => {{ if (isPlaying) pause(); else play(); }});
btnRewind.addEventListener('click', rewind);

// ===== 进度条 =====
seekSlider.addEventListener('input', (e) => {{
    if (!isSeeking) {{
        resumeAfterSeek = isPlaying;
        if (resumeAfterSeek) {{
            stopSyncLoop();
            pv.pause();
            stripVideo.pause();
            resetStripRateController();
        }}
    }}
    isSeeking = true;
    seekWrap.classList.add('seeking');
    const duration = Number.isFinite(pv.duration) ? pv.duration : 0;
    const progress = parseFloat(e.target.value) || 0;
    if (videoReady && duration > 0) seekTo(progress * duration);
    updateSeekTip(progress);
}});
seekSlider.addEventListener('pointermove', (e) => {{
    if (seekRectCache === null) seekRectCache = seekSlider.getBoundingClientRect();
    const progress = seekRectCache.width > 0 ? (e.clientX - seekRectCache.left) / seekRectCache.width : 0;
    if (!isSeeking) updateSeekTip(progress);
}});
seekSlider.addEventListener('pointerleave', () => {{ seekRectCache = null; }});
seekSlider.addEventListener('change', () => {{
    isSeeking = false;
    seekWrap.classList.remove('seeking');
    const shouldResume = resumeAfterSeek;
    resumeAfterSeek = false;
    if (resumeAfterStripBuffer) {{
        resumeFromStripBuffering();
    }} else if (shouldResume && isPlaying) {{
        syncStripToVideo(pv.currentTime, true);
        pv.play().then(() => {{
            if (isPlaying) startSyncLoop();
        }}).catch((error) => {{
            console.warn('resume after seek:', error);
            pause();
        }});
    }}
    renderStatus(pv.currentTime, true);
}});
seekSlider.addEventListener('pointerdown', () => seekWrap.classList.add('seeking'));
seekSlider.addEventListener('pointerup', () => {{
    if (!isSeeking) seekWrap.classList.remove('seeking');
}});

// ===== 速度 / 延迟 =====
speedSlider.addEventListener('input', (e) => setPlaybackRate(e.target.value));
speedInput.addEventListener('input', (e) => setPlaybackRate(e.target.value));
speedInput.addEventListener('change', () => {{
    setPlaybackRate(speedInput.value || 1);
    speedInput.value = basePlaybackRate.toFixed(2);
}});
delaySlider.addEventListener('input', (e) => setDelay(e.target.value));
delayInput.addEventListener('input', (e) => setDelay(e.target.value));
delayInput.addEventListener('change', () => {{
    setDelay(delayInput.value || 0);
    delayInput.value = delayMs;
}});

// ===== 键盘 =====
document.addEventListener('keydown', (e) => {{
    if (e.target instanceof HTMLInputElement) return;
    if (e.code === 'Space') {{
        e.preventDefault();
        if (isPlaying) pause(); else play();
    }} else if (e.code === 'ArrowLeft') {{
        e.preventDefault();
        seekTo(pv.currentTime - 1);
    }} else if (e.code === 'ArrowRight') {{
        e.preventDefault();
        seekTo(pv.currentTime + 1);
    }}
}});

function refreshAvailability() {{
    pv.hidden = !pvReady;
    videoEmpty.hidden = pvReady;
    stripVideoEmpty.hidden = stripReady;
    setVideoAvailable(pvReady && stripReady);
    if (pvReady) renderStatus(pv.currentTime, true);
}}

// ===== 视频事件 =====
pv.addEventListener('ended', () => pause());
pv.addEventListener('loadedmetadata', () => {{
    pvReady = true;
    seekSlider.value = 0;
    setPlaybackRate(parseFloat(speedSlider.value) || 1);
    refreshAvailability();
}});
pv.addEventListener('error', () => {{
    pvReady = false;
    refreshAvailability();
}});
pv.addEventListener('waiting', () => {{
    stripVideo.pause();
    stripVideo.playbackRate = basePlaybackRate;
}});
pv.addEventListener('playing', () => {{
    if (isPlaying) {{
        // The strip was already primed while both videos were paused.
        // Let the first presented PV frame drive its start; seeking again in
        // `playing` can use a decoder-ahead clock and make the strip lead.
        startSyncLoop();
    }}
}});
pv.addEventListener('seeking', () => stripVideo.pause());
pv.addEventListener('seeked', () => {{
    syncStripToVideo(pv.currentTime, true);
    // The first presented PV frame restarts the strip through syncLoop.
    // Starting it here would let the strip run during PV decoder warm-up.
    renderStatus(pv.currentTime, true);
}});
pv.addEventListener('timeupdate', () => {{
    if (!isPlaying) renderStatus(pv.currentTime, true);
}});

stripVideo.addEventListener('loadedmetadata', () => {{
    stripReady = true;
    stripVideo.playbackRate = basePlaybackRate;
    syncStripToVideo(pv.currentTime, true);
    startStripFrameObserver();
    refreshAvailability();
}});
stripVideo.addEventListener('error', () => {{
    stripReady = false;
    resumeAfterStripBuffer = false;
    refreshAvailability();
}});
stripVideo.addEventListener('waiting', pauseForStripBuffering);
stripVideo.addEventListener('stalled', pauseForStripBuffering);
stripVideo.addEventListener('canplay', resumeFromStripBuffering);

window.addEventListener('resize', () => {{
    seekRectCache = null;
}});

Object.assign(window.__RHYTHM_ANALYSIS__, {{
    stripTimeForVideo,
    syncStripToVideo,
    getSyncState: () => ({{
        videoTime: pv.currentTime,
        stripTime: stripVideo.currentTime,
        expectedStripTime: stripTimeForVideo(pv.currentTime),
        visualStripTime: latestStripFrameTime,
        visualDrift: lastVisualDrift,
        stripPlaybackRate: stripVideo.playbackRate,
        basePlaybackRate,
    }}),
}});

// ===== 初始状态 =====
updateSpeedUi(1);
updateDelayUi(0);
pvReady = pv.readyState >= 1;
stripReady = stripVideo.readyState >= 1 && Boolean(stripVideo.currentSrc);
setPlaybackRate(1);
if (stripReady) startStripFrameObserver();
refreshAvailability();
renderStatus(0, true);
</script>
<script>
// ===== 高性能分段 SVG 播放器 =====
// 数据中的 time 与 VIDEO_OFFSET 使用秒，手动 delay 使用毫秒，beat 使用累计拍数；
// SVG 几何使用源像素，由外层等比缩放到屏幕像素。
const PX_PER_BEAT_SVG = {PX_PER_BEAT};
const PAD_X_SVG = {PAD_X};
let displayScaleSvg = {SVG_SCALE};
const TIMINGS_SVG = {json.dumps(timings_js)};
const MEASURE_BOUNDARIES_SVG = {json.dumps(measure_boundaries)};
const METER_SECTIONS_SVG = {json.dumps(meter_sections, ensure_ascii=False)};
const VIDEO_OFFSET_SVG = {auto_offset};
const START_DISPLAY_BEAT_SVG = {start_display_beat};
const STRIP_WIDTH_SVG = {svg_w};
const SEGMENTS_SVG = {json.dumps(segments_js, ensure_ascii=False)};
const VIDEO_SOURCES_SVG = {json.dumps(video_sources_js, ensure_ascii=False)};
const HAS_SEGMENTS_SVG = SEGMENTS_SVG.length > 0;
const STATUS_INTERVAL_SVG_MS = 100;
const VIDEO_FRAME_SYNC_TOLERANCE_SVG = 1 / 60;
const VIDEO_FRAME_STALL_TIMEOUT_SVG_MS = 350;
const SEGMENT_BEATS_SVG = {SEGMENT_BEATS};
const SEGMENT_WINDOW_BEHIND_SVG = 2;
const SEGMENT_LOOKAHEAD_SECONDS_SVG = 10;
const SEGMENT_MIN_AHEAD_SVG = 4;
const SEGMENT_MAX_AHEAD_SVG = 14;
const SEGMENT_SOURCE_WARM_CONCURRENCY_SVG = 4;

const virtualStripSvg = document.getElementById('virtualStrip');
const fullStripSvg = document.getElementById('svgScroll');
const playMarkerSvg = document.querySelector('.play-marker');
const btnPlaySvg = document.getElementById('btnPlay');
const btnRewindSvg = document.getElementById('btnRewind');
const seekSliderSvg = document.getElementById('seekSlider');
const seekTipSvg = document.getElementById('seekTip');
const timeValSvg = document.getElementById('timeVal');
const speedSliderSvg = document.getElementById('speedSlider');
const speedInputSvg = document.getElementById('speedInput');
const delaySliderSvg = document.getElementById('delaySlider');
const delayInputSvg = document.getElementById('delayInput');
const pvSvg = document.getElementById('pv');
const videoEmptySvg = document.getElementById('videoEmpty');
const videoPreloadStatusSvg = document.getElementById('videoPreloadStatus');
const videoPreloadProgressSvg = document.getElementById('videoPreloadProgress');
const localFileWarningSvg = document.getElementById('localFileWarning');
const bpmNumberSvg = document.getElementById('bpmNumber');
const measureNumberSvg = document.getElementById('measureNumber');
const meterSignatureSvg = document.getElementById('meterSignature');
const seekWrapSvg = document.querySelector('.seek-wrap');

let playingSvg = false;
let seekingSvg = false;
let pvReadySvg = false;
let videoPreloadStateSvg = 'loading';
let segmentsReadySvg = !HAS_SEGMENTS_SVG;
let rafSvg = null;
let stripAnimationSvg = null;
let compositorScrollSvg = false;
let delaySvgMs = 0;
let markerCenterSvg = null;
let lastDistanceSvg = null;
let lastBpmSvg = null;
let lastMeasureSvg = null;
let lastMeterSvg = null;
let lastTimeTextSvg = null;
let lastSeekPercentSvg = null;
let lastSeekUiTimeSvg = null;
let seekRectSvg = null;
let timingIndexSvg = 0;
let lastStatusAtSvg = 0;
let clockMediaSvg = 0;
// clockMediaSvg/clockPerfSvg 构成媒体秒数与 performance.now() 毫秒数的锚点；
// 两次视频帧回调之间按播放速度连续推算，实际呈现帧负责持续校准。
let clockPerfSvg = 0;
let clockActiveSvg = false;
let renderedFramesSvg = 0;
let lastFrameAtSvg = null;
let maxFrameGapSvg = 0;
let lastStatsPublishAtSvg = 0;
let videoStallCountSvg = 0;
let presentedVideoTimeSvg = null;
let lastPresentedFrameAtSvg = null;
let videoFrameCallbackSvg = null;
let videoBufferingSvg = false;
const mountedSegmentsSvg = new Map();
// 源 Blob 缓存与已解码/挂载的图片分开：源文件可预取全曲，GPU 纹理只保留窗口附近。
const segmentSourceBlobsSvg = new Map();
const segmentSourcePromisesSvg = new Map();
let requestedSegmentWindowKeySvg = null;
let segmentWindowPromiseSvg = Promise.resolve();
let segmentWindowGenerationSvg = 0;
let segmentWindowFirstSvg = -1;
let segmentWindowLastSvg = -1;
let segmentLoadCountSvg = 0;
let segmentEvictionCountSvg = 0;
let segmentWindowUpdateCountSvg = 0;
let segmentDecodeFailureCountSvg = 0;

if (window.location.protocol === 'file:') {{
    localFileWarningSvg.hidden = false;
}}
document.body.dataset.rendererMode = 'segmented-svg';
document.body.dataset.clockMode = 'presented-video-frame-reanchored';
document.body.dataset.scrollDriver = 'initializing';
document.body.dataset.videoPreloadState = videoPreloadStateSvg;
document.body.dataset.svgSegmentCount = String(SEGMENTS_SVG.length);
document.body.dataset.svgSegmentsReady = String(segmentsReadySvg);
if (HAS_SEGMENTS_SVG) {{
    fullStripSvg.hidden = true;
}} else {{
    console.warn('分段 SVG 不完整，暂时使用完整 SVG。');
}}

function findTimingSvg(chartTime) {{
    // 缓存当前段用于顺序播放；任意 seek 跨段后用二分查找恢复正确区间。
    if (chartTime <= TIMINGS_SVG[0].time) {{
        timingIndexSvg = 0;
        return TIMINGS_SVG[0];
    }}
    const next = TIMINGS_SVG[timingIndexSvg + 1];
    if (
        chartTime >= TIMINGS_SVG[timingIndexSvg].time
        && (!next || chartTime < next.time)
    ) {{
        return TIMINGS_SVG[timingIndexSvg];
    }}
    let lo = 0;
    let hi = TIMINGS_SVG.length - 1;
    while (lo <= hi) {{
        const mid = (lo + hi) >> 1;
        if (TIMINGS_SVG[mid].time <= chartTime) lo = mid + 1;
        else hi = mid - 1;
    }}
    timingIndexSvg = Math.max(0, hi);
    return TIMINGS_SVG[timingIndexSvg];
}}

function videoStateSvg(videoTime) {{
    // 同一音符的 videoTime = chartTime + 自动偏移 + 手动延迟；谱面开始前保持起始拍。
    const chartTime = videoTime - VIDEO_OFFSET_SVG - delaySvgMs / 1000;
    if (chartTime <= TIMINGS_SVG[0].time) {{
        return {{
            beat: START_DISPLAY_BEAT_SVG,
            bpm: TIMINGS_SVG[0].bpm,
        }};
    }}
    const timing = findTimingSvg(chartTime);
    return {{
        beat: timing.beat
            + (chartTime - timing.time) * timing.bpm / 60,
        bpm: timing.bpm,
    }};
}}

function findMeasureNumberSvg(beat) {{
    // 求不大于当前拍的边界数量，边界容差避免浮点误差导致小节编号晚一帧切换。
    let lo = 0;
    let hi = MEASURE_BOUNDARIES_SVG.length;
    while (lo < hi) {{
        const mid = (lo + hi) >> 1;
        if (MEASURE_BOUNDARIES_SVG[mid] <= beat + 1e-6) lo = mid + 1;
        else hi = mid;
    }}
    return Math.max(1, Math.min(MEASURE_BOUNDARIES_SVG.length, lo));
}}

function findMeterSignatureSvg(beat) {{
    // 拍号只在节区起点改变，使用最后一个不晚于当前拍的节区。
    let lo = 0;
    let hi = METER_SECTIONS_SVG.length;
    while (lo < hi) {{
        const mid = (lo + hi) >> 1;
        if (METER_SECTIONS_SVG[mid].start_beat <= beat + 1e-6) lo = mid + 1;
        else hi = mid;
    }}
    return METER_SECTIONS_SVG[Math.max(0, lo - 1)].signature;
}}

function formatBpmSvg(value) {{
    return Number.isInteger(value)
        ? String(value)
        : value.toFixed(2).replace(/[.]?0+$/, '');
}}

function formatClockSvg(seconds) {{
    if (!Number.isFinite(seconds) || seconds < 0) return '0:00';
    const total = Math.floor(seconds);
    return Math.floor(total / 60) + ':'
        + String(total % 60).padStart(2, '0');
}}

function anchorClockSvg(
    mediaTime = pvReadySvg ? pvSvg.currentTime : 0,
    active = playingSvg
        && !seekingSvg
        && !pvSvg.paused
        && !pvSvg.ended,
    timestamp = performance.now()
) {{
    // 暂停、变速、跳转和实际呈现帧都重建锚点，禁止沿用失效的时间推算基准。
    clockMediaSvg = Number.isFinite(mediaTime) ? mediaTime : 0;
    clockPerfSvg = timestamp;
    clockActiveSvg = active;
}}

function playbackTimeSvg(timestamp = performance.now()) {{
    // 缓冲时停在最后可见帧；正常播放用单调时钟补足媒体时钟的离散更新。
    // 暂停或 seek 时直接取媒体时间，防止旧锚点把滚动条继续往前推。
    const actual = pvReadySvg && Number.isFinite(pvSvg.currentTime)
        ? pvSvg.currentTime
        : 0;
    if (videoBufferingSvg) {{
        return Number.isFinite(presentedVideoTimeSvg)
            ? presentedVideoTimeSvg
            : actual;
    }}
    if (
        !clockActiveSvg
        || !playingSvg
        || seekingSvg
        || pvSvg.paused
        || pvSvg.seeking
    ) {{
        return actual;
    }}
    const predicted = clockMediaSvg
        + (timestamp - clockPerfSvg) / 1000 * pvSvg.playbackRate;
    const duration = Number.isFinite(pvSvg.duration)
        ? pvSvg.duration
        : predicted;
    return Math.max(0, Math.min(duration, predicted));
}}

function layoutStripSvg() {{
    // 拍距与节奏点随轨道一起等比缩放，变速时保持十六分音符相切。
    const width = window.innerWidth;
    const height = Math.round(Math.min({MAX_BASE_HEIGHT}, width * .24,
        Math.max(64, window.innerHeight * {HEIGHT_RATIO})));
    // 页面隐藏或容器折叠时沿用上一次有效比例，避免偏移和分段窗口除以零。
    if (height <= 0) return;
    const compact = width <= 700 || window.innerHeight <= 620;
    const marker = width * (compact ? .20 : .168);
    displayScaleSvg = height / {svg_h};
    const diameter = {NOTE_OUTER_DIAMETER + 2} * displayScaleSvg;
    const plate = Math.max(0, Math.min(height * 173.2 / 130.8,
        width * (compact ? .16 : .105), marker - diameter / 2 - 6));
    const style = document.documentElement.style;
    style.setProperty('--rhythm-height', height + 'px');
    style.setProperty('--strip-scale', displayScaleSvg);
    style.setProperty('--label-top', {NOTE_AREA_H} * displayScaleSvg + 'px');
    style.setProperty('--marker-size', diameter + 'px');
    style.setProperty('--marker-top', {NOTE_CY} * displayScaleSvg - diameter / 2 + 'px');
    style.setProperty('--pentagon-width', plate + 'px');
    markerCenterSvg = null;
    lastDistanceSvg = null;
    seekRectSvg = null;
}}

function scrollDistanceSvg(beat) {{
    // 判定圆中心是屏幕像素，先除显示比例，再与源 SVG 中的拍位置相减。
    if (markerCenterSvg === null) {{
        const marker = playMarkerSvg.getBoundingClientRect();
        markerCenterSvg = marker.left + marker.width / 2;
    }}
    return beat * PX_PER_BEAT_SVG
        + PAD_X_SVG
        - markerCenterSvg / displayScaleSvg;
}}

function stripTransformSvg(beat) {{
    return 'translate3d(' + (-scrollDistanceSvg(beat)) + 'px,0,0)';
}}

function destroyStripAnimationSvg() {{
    if (stripAnimationSvg !== null) {{
        stripAnimationSvg.cancel();
        stripAnimationSvg = null;
    }}
    compositorScrollSvg = false;
    document.body.dataset.scrollDriver = 'request-animation-frame';
}}

function buildStripAnimationSvg() {{
    // 将每个 BPM 拐点映射到视频时间，生成分段线性的 transform 关键帧。
    // 浏览器合成线程可独立滚动，主线程只维护资源窗口和低频状态显示。
    destroyStripAnimationSvg();
    if (
        !HAS_SEGMENTS_SVG
        || typeof virtualStripSvg.animate !== 'function'
        || !Number.isFinite(pvSvg.duration)
        || pvSvg.duration <= 0
    ) {{
        return;
    }}
    const duration = pvSvg.duration;
    const points = [
        {{ time: 0, beat: videoStateSvg(0).beat }},
    ];
    for (const timing of TIMINGS_SVG) {{
        const videoTime = timing.time
            + VIDEO_OFFSET_SVG
            + delaySvgMs / 1000;
        if (videoTime > 0 && videoTime < duration) {{
            points.push({{ time: videoTime, beat: timing.beat }});
        }}
    }}
    points.push({{
        time: duration,
        beat: videoStateSvg(duration).beat,
    }});
    points.sort((left, right) => left.time - right.time);

    const keyframes = [];
    for (const point of points) {{
        const offset = Math.max(0, Math.min(1, point.time / duration));
        const previous = keyframes[keyframes.length - 1];
        const keyframe = {{
            offset,
            transform: stripTransformSvg(point.beat),
            easing: 'linear',
        }};
        if (previous && Math.abs(previous.offset - offset) < 1e-9) {{
            // 同一动画时刻只保留最后一个状态，避免零长区间产生冲突关键帧。
            keyframes[keyframes.length - 1] = keyframe;
        }} else {{
            keyframes.push(keyframe);
        }}
    }}
    if (keyframes.length === 1) {{
        keyframes.push({{ ...keyframes[0], offset: 1 }});
    }}
    stripAnimationSvg = virtualStripSvg.animate(keyframes, {{
        duration: duration * 1000,
        fill: 'both',
        easing: 'linear',
    }});
    stripAnimationSvg.pause();
    stripAnimationSvg.currentTime = Math.max(
        0,
        Math.min(duration, playbackTimeSvg())
    ) * 1000;
    stripAnimationSvg.playbackRate = pvSvg.playbackRate;
    compositorScrollSvg = true;
    document.body.dataset.scrollDriver = 'web-animations-compositor';
}}

function syncStripAnimationSvg(videoTime) {{
    // Web Animations 的 currentTime 使用毫秒，PV 的 currentTime 使用秒。
    if (!compositorScrollSvg || stripAnimationSvg === null) return;
    const duration = Number.isFinite(pvSvg.duration) ? pvSvg.duration : 0;
    stripAnimationSvg.currentTime = Math.max(
        0,
        Math.min(duration, videoTime)
    ) * 1000;
}}

function reanchorToVideoFrameSvg(
    videoTime, force = false, timestamp = performance.now(), displayTime = timestamp
) {{
    // 每个呈现帧都校准推算时钟；合成动画只在漂移超过容差时重定位，以保持平滑。
    if (!Number.isFinite(videoTime)) return;
    presentedVideoTimeSvg = videoTime;
    // mediaTime 是该帧预计上屏时刻的媒体时间，回调可能提前一个刷新周期。
    // 与合成动画比较前，先换算到同一时刻。缓冲时仍保留原始呈现帧。
    videoTime = Math.max(0, videoTime + (timestamp - displayTime) / 1000 * pvSvg.playbackRate);
    anchorClockSvg(videoTime, playingSvg && !videoBufferingSvg, timestamp);
    if (!compositorScrollSvg || stripAnimationSvg === null) return;
    const animationTime = Number(stripAnimationSvg.currentTime) / 1000;
    if (
        force
        || !Number.isFinite(animationTime)
        || Math.abs(animationTime - videoTime) > VIDEO_FRAME_SYNC_TOLERANCE_SVG
    ) {{
        syncStripAnimationSvg(videoTime);
    }}
}}

function observeVideoFrameSvg(timestamp, metadata) {{
    // metadata.mediaTime 对应实际送上屏幕的帧，缓冲恢复时必须以它重新开始滚动。
    videoFrameCallbackSvg = null;
    if (!playingSvg) return;
    const recovering = videoBufferingSvg;
    videoBufferingSvg = false;
    lastPresentedFrameAtSvg = timestamp;
    const videoTime = Number.isFinite(metadata.mediaTime)
        ? metadata.mediaTime
        : pvSvg.currentTime;
    const displayTime = Number.isFinite(metadata.mediaTime)
        && Number.isFinite(metadata.expectedDisplayTime)
        ? metadata.expectedDisplayTime : timestamp;
    reanchorToVideoFrameSvg(videoTime, recovering, timestamp, displayTime);
    if (recovering) startStripAnimationSvg(clockMediaSvg);
    scheduleVideoFrameSvg();
}}

function scheduleVideoFrameSvg() {{
    if (
        !playingSvg
        || videoFrameCallbackSvg !== null
        || typeof pvSvg.requestVideoFrameCallback !== 'function'
    ) return;
    videoFrameCallbackSvg = pvSvg.requestVideoFrameCallback(observeVideoFrameSvg);
}}

function stopVideoFramesSvg() {{
    if (
        videoFrameCallbackSvg !== null
        && typeof pvSvg.cancelVideoFrameCallback === 'function'
    ) {{
        pvSvg.cancelVideoFrameCallback(videoFrameCallbackSvg);
    }}
    videoFrameCallbackSvg = null;
}}

function pauseForVideoBufferingSvg() {{
    // 停住推算时钟和合成动画，避免网络/解码卡顿期间音符仍然穿过判定圆。
    if (!playingSvg || pvSvg.paused || pvSvg.seeking || seekingSvg) return;
    videoBufferingSvg = true;
    const mediaTime = Number.isFinite(presentedVideoTimeSvg)
        ? presentedVideoTimeSvg
        : (Number.isFinite(pvSvg.currentTime) ? pvSvg.currentTime : 0);
    anchorClockSvg(mediaTime, false);
    pauseStripAnimationSvg(mediaTime);
}}

function startStripAnimationSvg(videoTime) {{
    if (!compositorScrollSvg || stripAnimationSvg === null) return;
    stripAnimationSvg.pause();
    stripAnimationSvg.playbackRate = pvSvg.playbackRate;
    syncStripAnimationSvg(videoTime);
    stripAnimationSvg.play();
}}

function pauseStripAnimationSvg(videoTime) {{
    if (!compositorScrollSvg || stripAnimationSvg === null) return;
    stripAnimationSvg.pause();
    syncStripAnimationSvg(videoTime);
}}

function rebuildStripAnimationSvg(videoTime = playbackTimeSvg()) {{
    // 调整延迟或窗口尺寸会改变关键帧几何；重建后恢复此前时间与播放状态。
    const shouldPlay = playingSvg && clockActiveSvg;
    buildStripAnimationSvg();
    syncStripAnimationSvg(videoTime);
    if (shouldPlay && stripAnimationSvg !== null) {{
        stripAnimationSvg.playbackRate = pvSvg.playbackRate;
        stripAnimationSvg.play();
    }}
}}

function renderStripSvg(videoTime) {{
    const state = videoStateSvg(videoTime);
    const distance = scrollDistanceSvg(state.beat);
    if (compositorScrollSvg) {{
        // 合成线程负责持续滚动，主线程只记录状态供低频 UI 使用；
        // 暂停/跳转期间才主动对齐动画位置。
        lastDistanceSvg = distance;
        if (!playingSvg || seekingSvg || !clockActiveSvg) {{
            syncStripAnimationSvg(videoTime);
        }}
        return state;
    }}
    if (
        lastDistanceSvg === null
        || Math.abs(distance - lastDistanceSvg) >= 0.001
    ) {{
        const transform = 'translate3d(' + (-distance) + 'px,0,0)';
        if (HAS_SEGMENTS_SVG) virtualStripSvg.style.transform = transform;
        else fullStripSvg.style.transform = transform;
        lastDistanceSvg = distance;
    }}
    return state;
}}

function updateSeekFillSvg(progress) {{
    const clamped = Math.max(0, Math.min(1, progress));
    const value = Math.round(clamped * 1000) / 10 + '%';
    if (value !== lastSeekPercentSvg) {{
        seekSliderSvg.style.setProperty('--seek-progress', value);
        lastSeekPercentSvg = value;
    }}
}}

function updateStatusSvg(videoTime, state, force = false) {{
    // 文本或进度确实变化时才写 DOM；拖动过程中保留用户选择，避免被播放进度覆盖。
    if (state.bpm !== lastBpmSvg) {{
        lastBpmSvg = state.bpm;
        bpmNumberSvg.textContent = formatBpmSvg(state.bpm);
        bpmNumberSvg.style.setProperty('--number-ratio', Math.min(.26, 1.2 / bpmNumberSvg.textContent.length));
    }}
    const measure = findMeasureNumberSvg(state.beat);
    if (measure !== lastMeasureSvg) {{
        lastMeasureSvg = measure;
        measureNumberSvg.textContent = String(measure);
    }}
    const meter = findMeterSignatureSvg(state.beat);
    if (meter !== lastMeterSvg) {{
        lastMeterSvg = meter;
        meterSignatureSvg.textContent = meter;
    }}
    const duration = Number.isFinite(pvSvg.duration) ? pvSvg.duration : 0;
    if (
        force
        || seekingSvg
        || lastSeekUiTimeSvg === null
        || Math.abs(videoTime - lastSeekUiTimeSvg) >= 0.1
    ) {{
        const progress = duration > 0 ? videoTime / duration : 0;
        if (!seekingSvg) seekSliderSvg.value = progress;
        updateSeekFillSvg(
            seekingSvg
                ? Number.parseFloat(seekSliderSvg.value) || 0
                : progress
        );
        lastSeekUiTimeSvg = videoTime;
    }}
    const timeText = formatClockSvg(videoTime)
        + ' / ' + formatClockSvg(duration);
    if (timeText !== lastTimeTextSvg) {{
        lastTimeTextSvg = timeText;
        timeValSvg.textContent = timeText;
    }}
}}

function renderAllSvg(force = false) {{
    const videoTime = playbackTimeSvg();
    const state = renderStripSvg(videoTime);
    updateStatusSvg(videoTime, state, force);
    if (segmentsReadySvg) {{
        updateSegmentWindowSvg(videoTime).catch(handleSegmentWindowErrorSvg);
    }}
}}

function frameSvg(timestamp) {{
    // rAF 维护播放状态和诊断统计；若视频长时间没有呈现新帧，则冻结节奏条。
    // 小节、BPM、进度和分段窗口以较低频率更新，减少主线程每帧工作量。
    rafSvg = null;
    if (!playingSvg) return;
    if (pvSvg.paused) {{
        pauseSvg();
        return;
    }}
    // 没有视频帧回调时，播放启动和变速的解码延迟不能靠墙钟推算。
    if (
        typeof pvSvg.requestVideoFrameCallback !== 'function'
        && clockActiveSvg && !seekingSvg && !pvSvg.seeking
    ) {{
        reanchorToVideoFrameSvg(pvSvg.currentTime, false, timestamp);
    }}
    if (
        !videoBufferingSvg
        && typeof pvSvg.requestVideoFrameCallback === 'function'
        && lastPresentedFrameAtSvg !== null
        && timestamp - lastPresentedFrameAtSvg
            > VIDEO_FRAME_STALL_TIMEOUT_SVG_MS
    ) {{
        pauseForVideoBufferingSvg();
    }}
    if (lastFrameAtSvg !== null) {{
        maxFrameGapSvg = Math.max(maxFrameGapSvg, timestamp - lastFrameAtSvg);
    }}
    lastFrameAtSvg = timestamp;
    renderedFramesSvg += 1;
    const videoTime = playbackTimeSvg(timestamp);
    if (timestamp - lastStatsPublishAtSvg >= 1000) {{
        document.body.dataset.svgFrames = String(renderedFramesSvg);
        document.body.dataset.svgMaxFrameGap = maxFrameGapSvg.toFixed(3);
        document.body.dataset.svgVideoTime = videoTime.toFixed(4);
        lastStatsPublishAtSvg = timestamp;
    }}
    const state = renderStripSvg(videoTime);
    if (timestamp - lastStatusAtSvg >= STATUS_INTERVAL_SVG_MS) {{
        updateStatusSvg(videoTime, state);
        updateSegmentWindowSvg(videoTime).catch(handleSegmentWindowErrorSvg);
        lastStatusAtSvg = timestamp;
    }}
    rafSvg = requestAnimationFrame(frameSvg);
}}

function startFramesSvg() {{
    if (rafSvg === null) rafSvg = requestAnimationFrame(frameSvg);
}}

function stopFramesSvg() {{
    if (rafSvg !== null) cancelAnimationFrame(rafSvg);
    rafSvg = null;
}}

function updateVideoPreloadStatusSvg(message, state = 'loading') {{
    videoPreloadStateSvg = state;
    document.body.dataset.videoPreloadState = state;
    videoPreloadProgressSvg.textContent = message;
    videoPreloadStatusSvg.hidden = state !== 'loading';
}}

function waitForVideoReadyStateSvg(
    minimumReadyState,
    eventName,
    timeoutMs = 30000
) {{
    // 同时覆盖已经就绪、事件完成、解码失败和超时，结束后统一移除监听器。
    if (pvSvg.readyState >= minimumReadyState) return Promise.resolve();
    return new Promise((resolve, reject) => {{
        let timeoutId = null;
        const cleanup = () => {{
            pvSvg.removeEventListener(eventName, onReady);
            pvSvg.removeEventListener('error', onError);
            if (timeoutId !== null) clearTimeout(timeoutId);
        }};
        const onReady = () => {{
            cleanup();
            resolve();
        }};
        const onError = () => {{
            cleanup();
            reject(new Error('浏览器无法解码预览视频'));
        }};
        pvSvg.addEventListener(eventName, onReady, {{ once: true }});
        pvSvg.addEventListener('error', onError, {{ once: true }});
        timeoutId = setTimeout(() => {{
            cleanup();
            reject(new Error('等待视频解码超时'));
        }}, timeoutMs);
    }});
}}

async function prepareVideoSvg() {{
    // 逐个尝试兼容新旧目录的视频源，只读取元数据即可开放按需流式播放。
    // 本地 HTTP 服务提供 Range 支持；file: 页面无法按此路径正常加载资源。
    if (window.location.protocol === 'file:') {{
        throw new Error('请使用“打开分析页面.cmd”通过本地服务打开');
    }}
    let lastError = null;
    for (const source of VIDEO_SOURCES_SVG) {{
        try {{
            updateVideoPreloadStatusSvg(
                '正在读取媒体信息：' + source.src
            );
            pvSvg.preload = 'metadata';
            pvSvg.src = source.src;
            pvSvg.load();
            await waitForVideoReadyStateSvg(1, 'loadedmetadata');
            document.body.dataset.videoPreloadSource = source.src;
            updateVideoPreloadStatusSvg(
                '准备就绪',
                'ready'
            );
            refreshAvailabilitySvg();
            return;
        }} catch (error) {{
            lastError = error;
            pvSvg.removeAttribute('src');
            pvSvg.load();
        }}
    }}
    throw lastError || new Error('没有可用的音频或视频');
}}

function refreshAvailabilitySvg() {{
    // 必须同时具备视频元数据与初始 SVG 窗口，才允许用户启动播放和跳转。
    pvReadySvg = pvSvg.readyState >= 1 && Boolean(pvSvg.currentSrc);
    const ready = pvReadySvg && segmentsReadySvg;
    document.body.dataset.playerPreloadReady = String(ready);
    pvSvg.hidden = !pvReadySvg;
    videoEmptySvg.hidden = videoPreloadStateSvg !== 'error';
    videoPreloadStatusSvg.hidden = videoPreloadStateSvg !== 'loading';
    btnPlaySvg.disabled = !ready;
    btnPlaySvg.title = ready ? '播放' : '正在预热滚动条';
    btnRewindSvg.disabled = !ready;
    seekSliderSvg.disabled = !ready;
    speedSliderSvg.disabled = !ready;
    speedInputSvg.disabled = !ready;
    delaySliderSvg.disabled = !ready;
    delayInputSvg.disabled = !ready;
    if (pvReadySvg) renderAllSvg(true);
}}

function publishSegmentStatsSvg() {{
    document.body.dataset.svgMountedSegmentCount = String(
        mountedSegmentsSvg.size
    );
    document.body.dataset.svgCachedSourceCount = String(
        segmentSourceBlobsSvg.size
    );
    document.body.dataset.svgSegmentWindow = segmentWindowFirstSvg >= 0
        ? segmentWindowFirstSvg + ':' + segmentWindowLastSvg
        : '';
    document.body.dataset.svgSegmentLoads = String(segmentLoadCountSvg);
    document.body.dataset.svgSegmentEvictions = String(
        segmentEvictionCountSvg
    );
    document.body.dataset.svgSegmentWindowUpdates = String(
        segmentWindowUpdateCountSvg
    );
    document.body.dataset.svgSegmentDecodeFailures = String(
        segmentDecodeFailureCountSvg
    );
}}

function segmentWindowForTimeSvg(videoTime) {{
    // 保留当前位置后方少量分段，前方按未来十秒内的最高 BPM 和播放速度预估。
    // 预加载数量设置上下限，兼顾高 BPM/倍速播放与已解码图片的内存占用。
    const state = videoStateSvg(videoTime);
    const current = Math.max(0, Math.min(
        SEGMENTS_SVG.length - 1,
        Math.floor(Math.max(0, state.beat) / SEGMENT_BEATS_SVG)
    ));
    const playbackRate = Math.max(0.25, pvSvg.playbackRate || 1);
    const chartTime = videoTime - VIDEO_OFFSET_SVG - delaySvgMs / 1000;
    const horizon = chartTime
        + SEGMENT_LOOKAHEAD_SECONDS_SVG * playbackRate;
    let lookaheadBpm = state.bpm;
    for (const timing of TIMINGS_SVG) {{
        if (timing.time > horizon) break;
        if (timing.time >= chartTime) {{
            lookaheadBpm = Math.max(lookaheadBpm, timing.bpm);
        }}
    }}
    const lookaheadBeats = lookaheadBpm / 60
        * SEGMENT_LOOKAHEAD_SECONDS_SVG
        * playbackRate;
    const segmentWidth = SEGMENT_BEATS_SVG * PX_PER_BEAT_SVG * displayScaleSvg;
    const marker = markerCenterSvg ?? 0;
    const ahead = Math.max(
        Math.ceil((window.innerWidth - marker) / segmentWidth),
        SEGMENT_MIN_AHEAD_SVG,
        Math.min(
            SEGMENT_MAX_AHEAD_SVG,
            Math.ceil(lookaheadBeats / SEGMENT_BEATS_SVG) + 1
        )
    );
    return {{
        current,
        first: Math.max(0, current - Math.max(SEGMENT_WINDOW_BEHIND_SVG, Math.ceil(marker / segmentWidth))),
        last: Math.min(SEGMENTS_SVG.length - 1, current + ahead),
    }};
}}

function segmentSourceBlobSvg(index) {{
    // 复用已完成 Blob 或同一个在途 Promise，前台挂载和后台预热不会重复请求。
    if (segmentSourceBlobsSvg.has(index)) {{
        return Promise.resolve(segmentSourceBlobsSvg.get(index));
    }}
    if (segmentSourcePromisesSvg.has(index)) {{
        return segmentSourcePromisesSvg.get(index);
    }}
    const promise = fetch(SEGMENTS_SVG[index].src, {{ cache: 'force-cache' }})
        .then((response) => {{
            if (!response.ok) {{
                throw new Error(
                    'SVG 分段读取失败 ' + index + ': HTTP ' + response.status
                );
            }}
            return response.blob();
        }})
        .then((blob) => {{
            segmentSourcePromisesSvg.delete(index);
            segmentSourceBlobsSvg.set(index, blob);
            publishSegmentStatsSvg();
            return blob;
        }})
        .catch((error) => {{
            segmentSourcePromisesSvg.delete(index);
            throw error;
        }});
    segmentSourcePromisesSvg.set(index, promise);
    return promise;
}}

function waitForSegmentImageSvg(image) {{
    // decode() 确认图片可绘制；旧浏览器退回 load/error 事件。
    if (typeof image.decode === 'function') return image.decode();
    return new Promise((resolve, reject) => {{
        image.addEventListener('load', resolve, {{ once: true }});
        image.addEventListener('error', reject, {{ once: true }});
    }});
}}

function insertSegmentImageSvg(index, image) {{
    // 按分段编号插入 DOM，使出血重叠区的覆盖顺序与全曲坐标顺序一致。
    for (const mounted of virtualStripSvg.children) {{
        if (Number(mounted.dataset.segmentIndex) > index) {{
            virtualStripSvg.insertBefore(image, mounted);
            return;
        }}
    }}
    virtualStripSvg.appendChild(image);
}}

function releaseMountedSegmentSvg(record) {{
    // 标记取消可拦住仍在等待解码的异步任务；移除图片并撤销 URL 释放挂载资源。
    record.cancelled = true;
    if (record.image !== null) {{
        record.image.remove();
        record.image.removeAttribute('src');
    }}
    if (record.objectUrl !== null) {{
        URL.revokeObjectURL(record.objectUrl);
        record.objectUrl = null;
    }}
}}

function unmountSegmentSvg(index) {{
    const record = mountedSegmentsSvg.get(index);
    if (!record) return;
    mountedSegmentsSvg.delete(index);
    releaseMountedSegmentSvg(record);
    segmentEvictionCountSvg += 1;
    publishSegmentStatsSvg();
}}

function mountSegmentSvg(index, priority = 'auto') {{
    // 每段共享一个挂载任务，先从 Blob 解码，失败时回退到原始 URL。
    // 图片完全解码后才插入；用户跳转造成任务过期时，不能重新挂上旧窗口的图片。
    const existing = mountedSegmentsSvg.get(index);
    if (existing) return existing.promise;
    const segment = SEGMENTS_SVG[index];
    const record = {{
        index,
        image: null,
        objectUrl: null,
        ready: false,
        cancelled: false,
        promise: null,
    }};
    record.promise = (async () => {{
        const image = document.createElement('img');
        record.image = image;
        image.className = 'svg-segment';
        image.width = segment.width;
        image.height = {svg_h};
        image.decoding = 'async';
        image.loading = 'eager';
        image.fetchPriority = priority;
        image.draggable = false;
        image.alt = '';
        image.dataset.segmentIndex = String(index);
        image.setAttribute('aria-hidden', 'true');
        image.style.left = segment.x + 'px';
        image.style.width = segment.width + 'px';
        try {{
            const blob = await segmentSourceBlobSvg(index);
            if (record.cancelled) return null;
            record.objectUrl = URL.createObjectURL(blob);
            image.src = record.objectUrl;
            await waitForSegmentImageSvg(image);
        }} catch (blobError) {{
            if (record.cancelled) return null;
            if (record.objectUrl !== null) {{
                URL.revokeObjectURL(record.objectUrl);
                record.objectUrl = null;
            }}
            image.src = segment.src;
            try {{
                await waitForSegmentImageSvg(image);
            }} catch (directError) {{
                directError.cause = blobError;
                throw directError;
            }}
        }}
        if (
            record.cancelled
            || mountedSegmentsSvg.get(index) !== record
        ) {{
            releaseMountedSegmentSvg(record);
            return null;
        }}
        insertSegmentImageSvg(index, image);
        record.ready = true;
        segmentLoadCountSvg += 1;
        publishSegmentStatsSvg();
        return image;
    }})().catch((error) => {{
        if (!record.cancelled) {{
            segmentDecodeFailureCountSvg += 1;
            if (mountedSegmentsSvg.get(index) === record) {{
                mountedSegmentsSvg.delete(index);
            }}
            releaseMountedSegmentSvg(record);
            publishSegmentStatsSvg();
            throw error;
        }}
        return null;
    }});
    mountedSegmentsSvg.set(index, record);
    publishSegmentStatsSvg();
    return record.promise;
}}

function updateSegmentWindowSvg(videoTime) {{
    // 新窗口全部就绪后再淘汰旧图片，减少跳转时的空白；generation 阻止
    // 较早的异步加载结果覆盖后一次跳转已经提交的窗口。
    if (!HAS_SEGMENTS_SVG) return Promise.resolve();
    const windowRange = segmentWindowForTimeSvg(videoTime);
    const key = windowRange.first + ':' + windowRange.last;
    if (key === requestedSegmentWindowKeySvg) {{
        return segmentWindowPromiseSvg;
    }}
    requestedSegmentWindowKeySvg = key;
    const generation = ++segmentWindowGenerationSvg;
    const wanted = new Set();
    const ordered = [windowRange.current];
    // 优先当前位置，再交替扩展前后邻居；最近的分段使用更高的加载优先级。
    for (let distance = 1; ; distance++) {{
        let added = false;
        const ahead = windowRange.current + distance;
        const behind = windowRange.current - distance;
        if (ahead <= windowRange.last) {{
            ordered.push(ahead);
            added = true;
        }}
        if (behind >= windowRange.first) {{
            ordered.push(behind);
            added = true;
        }}
        if (!added) break;
    }}
    for (const index of ordered) wanted.add(index);
    for (const [index, record] of mountedSegmentsSvg) {{
        const committed = index >= segmentWindowFirstSvg
            && index <= segmentWindowLastSvg;
        if (!wanted.has(index) && !record.ready && !committed) {{
            unmountSegmentSvg(index);
        }}
    }}
    segmentWindowPromiseSvg = Promise.all(ordered.map((index) => (
        mountSegmentSvg(
            index,
            Math.abs(index - windowRange.current) <= 1 ? 'high' : 'auto'
        )
    ))).then(() => {{
        if (generation !== segmentWindowGenerationSvg) return;
        for (const index of Array.from(mountedSegmentsSvg.keys())) {{
            if (!wanted.has(index)) unmountSegmentSvg(index);
        }}
        segmentWindowFirstSvg = windowRange.first;
        segmentWindowLastSvg = windowRange.last;
        segmentWindowUpdateCountSvg += 1;
        publishSegmentStatsSvg();
    }}).catch((error) => {{
        if (generation === segmentWindowGenerationSvg) {{
            requestedSegmentWindowKeySvg = null;
        }}
        throw error;
    }});
    return segmentWindowPromiseSvg;
}}

async function warmSegmentSourcesSvg() {{
    // 有界并发只预热源 Blob，不创建图片或 GPU 纹理；失败留待实际挂载时重试。
    let cursor = 0;
    const worker = async () => {{
        while (cursor < SEGMENTS_SVG.length) {{
            const index = cursor++;
            await segmentSourceBlobSvg(index).catch(() => null);
        }}
    }};
    await Promise.all(Array.from(
        {{ length: SEGMENT_SOURCE_WARM_CONCURRENCY_SVG }},
        () => worker()
    ));
}}

function handleSegmentWindowErrorSvg(error) {{
    console.warn('SVG segment window:', error);
}}

function prepareSegmentsSvg() {{
    if (!HAS_SEGMENTS_SVG) {{
        segmentsReadySvg = true;
        refreshAvailabilitySvg();
        return Promise.resolve();
    }}
    return updateSegmentWindowSvg(0).then(() => {{
        // 给浏览器两次绘制机会上传初始矢量图片纹理，再启用播放，减少首帧卡顿。
        return new Promise((resolve) => requestAnimationFrame(() => {{
            requestAnimationFrame(resolve);
        }}));
    }}).then(() => {{
        segmentsReadySvg = true;
        document.body.dataset.svgSegmentsReady = 'true';
        document.body.dataset.svgResidentStrategy = 'windowed-vector';
        rebuildStripAnimationSvg();
        refreshAvailabilitySvg();
        setTimeout(() => warmSegmentSourcesSvg(), 0);
    }});
}}

function playSvg() {{
    // 先记录播放意图，等 PV 的 playing/呈现帧事件再激活滚动时钟。
    if (playingSvg || btnPlaySvg.disabled) return;
    playingSvg = true;
    btnPlaySvg.textContent = 'Ⅱ';
    btnPlaySvg.title = '暂停';
    btnPlaySvg.setAttribute('aria-label', '暂停');
    pvSvg.muted = false;
    videoBufferingSvg = false;
    anchorClockSvg(pvSvg.currentTime, false);
    startFramesSvg();
    pvSvg.play().catch((error) => {{
        console.warn('video play:', error);
        pauseSvg();
    }});
}}

function pauseSvg() {{
    // 在改变播放状态前取得停止时间，并同时停掉 rAF、视频帧监听和合成动画。
    const pausedTime = playbackTimeSvg();
    playingSvg = false;
    btnPlaySvg.textContent = '▶';
    btnPlaySvg.title = '播放';
    btnPlaySvg.setAttribute('aria-label', '播放');
    pvSvg.pause();
    stopFramesSvg();
    stopVideoFramesSvg();
    videoBufferingSvg = false;
    pauseStripAnimationSvg(pausedTime);
    anchorClockSvg(pausedTime, false);
    renderAllSvg(true);
}}

function seekSvg(time) {{
    // 将目标秒数限制在视频范围内；异步 seek 完成前保持动画暂停并更新资源窗口。
    if (!pvReadySvg || !Number.isFinite(time)) return;
    const duration = Number.isFinite(pvSvg.duration) ? pvSvg.duration : time;
    stopVideoFramesSvg();
    videoBufferingSvg = false;
    presentedVideoTimeSvg = null;
    lastPresentedFrameAtSvg = null;
    pvSvg.currentTime = Math.max(0, Math.min(duration, time));
    anchorClockSvg(pvSvg.currentTime, false);
    pauseStripAnimationSvg(pvSvg.currentTime);
    renderAllSvg(true);
}}

function setRateSvg(value) {{
    // 变速前保存当前推算时间，再同步媒体与动画倍率，避免锚点时间发生跳变。
    const parsed = Number.parseFloat(value);
    if (!Number.isFinite(parsed)) return;
    const rate = Math.max(
        0.25,
        Math.min(2, Math.round(parsed * 100) / 100)
    );
    const current = playbackTimeSvg();
    pvSvg.playbackRate = rate;
    anchorClockSvg(current, clockActiveSvg);
    rebuildStripAnimationSvg(current);
    renderAllSvg(true);
    const progress = (rate - 0.25) / 1.75 * 100;
    speedSliderSvg.style.setProperty('--speed-progress', progress + '%');
    speedSliderSvg.value = rate.toFixed(2);
    if (document.activeElement !== speedInputSvg) {{
        speedInputSvg.value = rate.toFixed(2);
    }}
}}

function setDelaySvg(value) {{
    // 手动微调限制在 ±1000 ms；偏移改变 BPM 关键帧在视频中的位置，必须重建动画。
    const parsed = Number.parseFloat(value);
    if (!Number.isFinite(parsed)) return;
    delaySvgMs = Math.max(-1000, Math.min(1000, Math.round(parsed)));
    const percent = (delaySvgMs + 1000) / 20;
    const start = delaySvgMs >= 0 ? 50 : percent;
    const end = delaySvgMs >= 0 ? percent : 50;
    delaySliderSvg.style.setProperty('--delay-fill-start', start + '%');
    delaySliderSvg.style.setProperty('--delay-fill-end', end + '%');
    delaySliderSvg.value = delaySvgMs;
    if (document.activeElement !== delayInputSvg) {{
        delayInputSvg.value = delaySvgMs;
    }}
    rebuildStripAnimationSvg();
    renderAllSvg(true);
}}

btnPlaySvg.addEventListener('click', () => {{
    if (playingSvg) pauseSvg();
    else playSvg();
}});
btnRewindSvg.addEventListener('click', () => {{
    pauseSvg();
    seekSvg(0);
}});

// input 连续预览拖动位置，change 表示本次拖动提交并恢复正常的时钟推算。
seekSliderSvg.addEventListener('input', (event) => {{
    seekingSvg = true;
    seekWrapSvg.classList.add('seeking');
    const duration = Number.isFinite(pvSvg.duration) ? pvSvg.duration : 0;
    const progress = Number.parseFloat(event.target.value) || 0;
    if (duration > 0) seekSvg(progress * duration);
    seekTipSvg.textContent = formatClockSvg(progress * duration);
    seekTipSvg.style.left = progress * 100 + '%';
}});
seekSliderSvg.addEventListener('change', () => {{
    seekingSvg = false;
    seekWrapSvg.classList.remove('seeking');
    anchorClockSvg();
    renderAllSvg(true);
}});
seekSliderSvg.addEventListener('pointermove', (event) => {{
    if (seekRectSvg === null) {{
        seekRectSvg = seekSliderSvg.getBoundingClientRect();
    }}
    const progress = seekRectSvg.width > 0
        ? (event.clientX - seekRectSvg.left) / seekRectSvg.width
        : 0;
    if (!seekingSvg) {{
        seekTipSvg.textContent = formatClockSvg(
            progress * (Number.isFinite(pvSvg.duration) ? pvSvg.duration : 0)
        );
        seekTipSvg.style.left = progress * 100 + '%';
    }}
}});
seekSliderSvg.addEventListener('pointerleave', () => {{
    seekRectSvg = null;
}});

speedSliderSvg.addEventListener('input', (event) => {{
    setRateSvg(event.target.value);
}});
speedInputSvg.addEventListener('input', (event) => {{
    setRateSvg(event.target.value);
}});
speedInputSvg.addEventListener('change', () => {{
    setRateSvg(speedInputSvg.value || 1);
    speedInputSvg.value = pvSvg.playbackRate.toFixed(2);
}});
delaySliderSvg.addEventListener('input', (event) => {{
    setDelaySvg(event.target.value);
}});
delayInputSvg.addEventListener('input', (event) => {{
    setDelaySvg(event.target.value);
}});
delayInputSvg.addEventListener('change', () => {{
    setDelaySvg(delayInputSvg.value || 0);
    delayInputSvg.value = delaySvgMs;
}});

// 编辑输入框时不处理全局快捷键，避免空格/方向键影响文本输入。
document.addEventListener('keydown', (event) => {{
    if (event.target instanceof HTMLInputElement) return;
    if (event.code === 'Space') {{
        event.preventDefault();
        if (playingSvg) pauseSvg();
        else playSvg();
    }} else if (event.code === 'ArrowLeft') {{
        event.preventDefault();
        seekSvg(pvSvg.currentTime - 1);
    }} else if (event.code === 'ArrowRight') {{
        event.preventDefault();
        seekSvg(pvSvg.currentTime + 1);
    }}
}});

pvSvg.addEventListener('loadedmetadata', () => {{
    seekSliderSvg.value = 0;
    refreshAvailabilitySvg();
    anchorClockSvg(0, false);
    setRateSvg(Number.parseFloat(speedSliderSvg.value) || 1);
}});
pvSvg.addEventListener('playing', () => {{
    if (!playingSvg) return;
    // `playing` 也会在解码卡顿恢复时触发。每次都以 PV 重新锚定，
    // 再由首个实际呈现帧修正解码时钟与可见画面的差值。
    videoBufferingSvg = false;
    lastPresentedFrameAtSvg = performance.now();
    reanchorToVideoFrameSvg(pvSvg.currentTime, true);
    startStripAnimationSvg(pvSvg.currentTime);
    scheduleVideoFrameSvg();
    startFramesSvg();
}});
pvSvg.addEventListener('waiting', () => {{
    videoStallCountSvg += 1;
    document.body.dataset.videoStallCount = String(videoStallCountSvg);
    pauseForVideoBufferingSvg();
}});
pvSvg.addEventListener('stalled', () => {{
    // 暂时没有新数据下载时，已缓冲的视频仍可正常播放。
    if (pvSvg.readyState >= HTMLMediaElement.HAVE_FUTURE_DATA) return;
    videoStallCountSvg += 1;
    document.body.dataset.videoStallCount = String(videoStallCountSvg);
    pauseForVideoBufferingSvg();
}});
pvSvg.addEventListener('seeking', () => {{
    stopVideoFramesSvg();
    anchorClockSvg(pvSvg.currentTime, false);
    pauseStripAnimationSvg(pvSvg.currentTime);
}});
pvSvg.addEventListener('seeked', () => {{
    anchorClockSvg();
    if (playingSvg) {{
        lastPresentedFrameAtSvg = performance.now();
        startStripAnimationSvg(pvSvg.currentTime);
        scheduleVideoFrameSvg();
    }}
    renderAllSvg(true);
}});
pvSvg.addEventListener('ended', pauseSvg);
pvSvg.addEventListener('pause', () => {{
    if (playingSvg && !pvSvg.ended && !seekingSvg) pauseSvg();
}});
pvSvg.addEventListener('error', refreshAvailabilitySvg);
pvSvg.addEventListener('timeupdate', () => {{
    if (!playingSvg) renderAllSvg(true);
}});

// 视口变化使判定圆中心与进度条矩形缓存失效，需同步重建滚动动画的几何。
window.addEventListener('resize', () => {{
    layoutStripSvg();
    rebuildStripAnimationSvg();
    renderAllSvg(true);
}});

window.__RHYTHM_ANALYSIS__ = {{
    timings: TIMINGS_SVG,
    MEASURE_BOUNDARIES: MEASURE_BOUNDARIES_SVG,
    METER_SECTIONS: METER_SECTIONS_SVG,
    videoTimeToState: videoStateSvg,
    findMeasureNumber: findMeasureNumberSvg,
    findMeterSignature: findMeterSignatureSvg,
    getRenderStats: () => ({{
        renderedFrames: renderedFramesSvg,
        maxFrameGapMs: maxFrameGapSvg,
        segmentCount: SEGMENTS_SVG.length,
        mountedSegmentCount: mountedSegmentsSvg.size,
        cachedSegmentSourceCount: segmentSourceBlobsSvg.size,
        segmentWindow: [segmentWindowFirstSvg, segmentWindowLastSvg],
        segmentLoads: segmentLoadCountSvg,
        segmentEvictions: segmentEvictionCountSvg,
        segmentWindowUpdates: segmentWindowUpdateCountSvg,
        segmentDecodeFailures: segmentDecodeFailureCountSvg,
        segmentResidentStrategy: 'windowed-vector',
        segmentsReady: segmentsReadySvg,
        usingSegments: HAS_SEGMENTS_SVG,
        videoPreloadState: videoPreloadStateSvg,
        videoStreaming: pvReadySvg && !pvSvg.currentSrc.startsWith('blob:'),
        videoStallCount: videoStallCountSvg,
        clockMode: 'presented-video-frame-reanchored',
        scrollDriver: compositorScrollSvg
            ? 'web-animations-compositor'
            : 'request-animation-frame',
        videoTime: playbackTimeSvg(),
        scrollDistance: lastDistanceSvg,
    }}),
}};

// 视频元数据与首个分段窗口独立准备；统一的可用性检查在两者就绪后开放控件。
layoutStripSvg();
setRateSvg(1);
setDelaySvg(0);
refreshAvailabilitySvg();
publishSegmentStatsSvg();
prepareSegmentsSvg().catch((error) => {{
    console.error('SVG segment preload:', error);
    document.body.dataset.svgSegmentsReady = 'false';
    refreshAvailabilitySvg();
}});
prepareVideoSvg().catch((error) => {{
    console.error('video metadata:', error);
    videoEmptySvg.title = String(error);
    updateVideoPreloadStatusSvg(String(error), 'error');
    refreshAvailabilitySvg();
}});
renderAllSvg(true);
</script>
</body>
</html>"""

    with open(out_path, 'w', encoding='utf-8') as f:
        f.write(html_content)
    write_analysis_launcher(html_dir)
    # 上面的分段补建可能改变输入集合，缓存必须记录最终指纹，避免下一次重复构建。
    final_fingerprint = _html_input_fingerprint(song_root, diff_id, offset)
    build_cache.update("analysis_html", final_fingerprint, [out_path])
    build_cache.save()
    print(f'  ✓ {out_path}')
    return str(out_path)


def available_chart_difficulties(song_dir):
    """返回该曲要生成页面的难度 id 列表（未指定 -diff 时的默认处理范围）。

    依据实际解析出的谱面选择（通常限 MASTER/Re:MASTER，见
    default_target_difficulties）；maidata.txt 缺失时返回空列表。
    """
    maidata = os.path.join(song_dir, 'maidata.txt')
    if not os.path.exists(maidata):
        return []
    return default_target_difficulties(parse_maidata(maidata).charts)


def output_needs_regeneration(
    song_dir, difficulty, out_path, force=False, offset=0.0,
):
    """判断指定难度的 HTML 输出是否过期、需要重建。

    force 为 True 恒判定需要重建；否则用当前输入指纹与 BuildCache 记录比对，
    指纹不一致（或输出未记录于缓存、即产物缺失）都视为需要重建。
    """
    if force:
        return True
    cache = BuildCache(song_dir, difficulty)
    fingerprint = _html_input_fingerprint(song_dir, difficulty, offset)
    return not cache.matches("analysis_html", fingerprint, [out_path])


def main():
    """批量生成歌曲页面，跳过有效缓存并用退出码汇总缺失输入或生成异常。"""
    ap = argparse.ArgumentParser(description='maimai 节奏解析网页生成')
    ap.add_argument('-i', '--input', default=None, help='歌曲根目录')
    ap.add_argument('-d', '--dir', default=None, help='只处理指定曲目名')
    ap.add_argument('-diff', '--difficulty', type=int, default=None,
                    help='难度 ID；不指定则默认只处理 MASTER/Re:MASTER')
    ap.add_argument('-offset', '--offset', type=float, default=0.0, help='初始延迟 (秒)')
    ap.add_argument('-f', '--force', action='store_true', help='强制重新生成')
    args = ap.parse_args()

    base_dir = os.path.abspath(args.input) if args.input else str(PROJECT_ROOT)
    if not os.path.isdir(base_dir):
        print(f'错误: {base_dir} 不存在')
        sys.exit(1)

    songs = find_song_dirs(base_dir, args.dir)
    if not songs:
        print(f'在 {base_dir} 下未找到含 maidata.txt 的目录')
        return

    difficulty_label = (DIFFICULTY_NAMES.get(args.difficulty, args.difficulty)
                        if args.difficulty is not None else '默认 MASTER/Re:MASTER')
    print(f'发现 {len(songs)} 首歌曲, {difficulty_label}\n')
    failures = 0
    # 逐曲、逐难度处理：未指定 -diff 时按各曲实际难度集合生成。
    for sd, sid in songs:
        difficulties = ([args.difficulty] if args.difficulty is not None
                        else available_chart_difficulties(sd))
        if not difficulties:
            print(f'  [{sid}] 未发现可生成的谱面难度')
            failures += 1
            continue
        for difficulty in difficulties:
            out_path = analysis_html_path(sd, difficulty)
            if not output_needs_regeneration(
                sd, difficulty, out_path, args.force, args.offset,
            ):
                print(f'  [{sid}] 已有 {out_path.relative_to(sd)}, 跳过 (-f 强制)')
                continue
            try:
                if generate_html(
                    sd, sid, difficulty, args.offset, force=args.force,
                ) is None:
                    failures += 1
            except Exception as e:
                import traceback
                print(f'  [{sid}] {DIFFICULTY_NAMES.get(difficulty, difficulty)} ✗ {e}')
                traceback.print_exc()
                failures += 1
    # 汇总退出码：任一歌曲输入缺失或生成异常都记为失败，以退出码 1 结束便于
    # 脚本/CI 感知；全部成功返回 0。
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
