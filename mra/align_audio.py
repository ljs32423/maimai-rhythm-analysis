#!/usr/bin/env python3
"""
音频自动对齐 v4 — 原曲与预览音轨相关匹配
========================================
优先对 track.mp3 与谱面预览视频的整段音轨做能量包络相关匹配，再用波形细化。
没有原曲或匹配置信度不足时，才回退到首个持续高能量 onset 检测。

用法:
  python align_audio.py -d "WiPE OUT MEMORIES"         # 自动对齐 MASTER
  python align_audio.py -d "WiPE OUT MEMORIES" -diff 4 # 指定难度

与其它模块的关系: desktop_backend.analyze 的 alignment 步骤与 run_all 的第 4 步
都会调用 align_song；二者在写 manifest 前要求对齐成功，防止固化过期偏移。
关键约定: 偏移以秒写入 <难度>_offset 文件（同目录 alignment.json 记录输入指纹），
修改匹配算法时必须递增 ALIGNMENT_CACHE_REVISION，避免误复用旧算法缓存。
"""
import argparse
import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path
import numpy as np

from .simai_parser import parse_maidata
from .visualize import AnalysisContext, compute_rhythm_events
from .difficulty import (DIFFICULTY_NAMES, default_target_difficulties,
                         find_preview_video, offset_file_path, preview_video_candidates)
from .song_library import PROJECT_ROOT, find_song_dirs
from .media_tools import require_binary
from .build_cache import file_fingerprint, fingerprint_digest, media_fingerprint

ALIGN_SAMPLE_RATE = 22050  # 单位 Hz；预览与原曲使用相同采样率，才能直接比较采样点位移。
# 修改匹配算法时递增版本，使已有偏移不能误用旧算法的缓存。
ALIGNMENT_CACHE_REVISION = 3


def write_offset_file(path, offset):
    """以秒保存视频相对谱面的偏移，保留四位小数并原子替换目标文件。

    正偏移表示视频中的同一音符比谱面时间更晚出现。只允许有限数值；临时文件
    放在目标目录并先刷新到磁盘，避免页面读取时看到空文件或半写入的结果。
    """
    value = float(offset)
    if not math.isfinite(value):
        raise ValueError(f'无效的音频偏移: {offset!r}')
    output = os.fspath(path)
    directory = os.path.dirname(output) or '.'
    os.makedirs(directory, exist_ok=True)
    handle, temporary = tempfile.mkstemp(
        prefix=f'.{os.path.basename(output)}.', suffix='.tmp', dir=directory,
    )
    try:
        with os.fdopen(handle, 'w', encoding='utf-8', newline='\n') as stream:
            stream.write(f'{value:.4f}\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, output)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)


def alignment_cache_path(offset_path: str | Path) -> Path:
    """返回偏移文件同目录下的缓存元数据路径。"""
    return Path(offset_path).with_name("alignment.json")


def _alignment_fingerprint(
    maidata: str | Path,
    video_path: str | Path,
    track_path: str | Path,
    difficulty: int,
) -> tuple[str, dict]:
    """同时返回输入摘要和可检查的原始指纹字段，用于判定对齐结果能否复用。"""
    inputs = {
        "revision": ALIGNMENT_CACHE_REVISION,
        "difficulty": int(difficulty),
        "sample_rate": ALIGN_SAMPLE_RATE,
        "maidata": file_fingerprint(maidata),
        "preview": media_fingerprint(video_path),
        "track": media_fingerprint(track_path),
    }
    return fingerprint_digest(inputs), inputs


def _read_cached_alignment(
    offset_path: str | Path,
    fingerprint: str,
) -> float | None:
    """仅在偏移有效且输入指纹一致时返回秒数；缺失、损坏或过期均视为未命中。"""
    output = Path(offset_path)
    metadata = alignment_cache_path(output)
    try:
        value = float(output.read_text(encoding="utf-8").strip())
        data = json.loads(metadata.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if (
        not math.isfinite(value)
        or not isinstance(data, dict)
        or data.get("fingerprint") != fingerprint
    ):
        return None
    return value


def _write_alignment_cache(
    offset_path: str | Path,
    fingerprint: str,
    inputs: dict,
) -> None:
    """原子保存算法及媒体输入指纹；调用方应先成功写入对应的偏移文件。"""
    output = alignment_cache_path(offset_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(
        prefix=f".{output.name}.", suffix=".tmp", dir=output.parent,
    )
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(
                {"version": 1, "fingerprint": fingerprint, "inputs": inputs},
                stream,
                ensure_ascii=False,
                indent=2,
            )
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, output)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)


def extract_audio_mono(path, sr=22050, duration=None):
    """
    以媒体时间零点为起点，解码为指定采样率的单声道 PCM。

    sr 的单位为 Hz，duration 为可选的截取秒数。返回归一化 float32 波形及
    采样率，波形一个元素对应一个采样点；无法解码时返回 (None, sr)。
    """
    # 直接导出 PCM 会丢掉音频流相对视频的起始时间戳。按 PTS 补齐前导静音或
    # 裁掉零点以前的采样，让相关匹配和首音检测得到的秒数都落在播放器时间轴上。
    cmd = [
        require_binary("ffmpeg"), '-nostdin', '-loglevel', 'error', '-i', path, '-vn', '-ac', '1',
        '-af', f'aresample={sr}:first_pts=0', '-f', 's16le',
    ]
    if duration:
        cmd += ['-t', str(duration)]
    result = subprocess.run([*cmd, 'pipe:1'], capture_output=True)
    if result.returncode != 0 or not result.stdout:
        return None, sr
    audio = np.frombuffer(result.stdout, dtype='<i2').astype(np.float32) / 32768.0
    return audio, sr


def detect_first_onset(audio, sr, min_duration=0.3):
    """
    检测首个持续高能量的 onset (tap 音效到达判定线)。
    用于回退方案: 整曲匹配失败时，用能量检测找到第一个明显的 tap 音效。
    min_duration 的单位为秒，候选窗口中超过六成帧达到半阈值才接受，
    因而允许持续音中存在短暂低谷。返回相对视频音轨开头的秒数，未找到则为 None。
    """
    if audio is None or len(audio) < min_duration * sr:
        return None

    frame_size = max(1, int(sr * 0.005))
    hop = max(1, int(sr * 0.0025))
    energy = []
    for i in range(0, len(audio) - frame_size + 1, hop):
        e = np.sqrt(np.mean(audio[i:i+frame_size]**2))
        energy.append(e)
    if not energy:
        return None
    energy = np.array(energy)
    energy_smooth = np.convolve(np.pad(energy, 2, mode="symmetric"), np.full(5, .2),
                                mode="valid").astype(energy.dtype)

    # 用非静音帧的分位数适应音量，再设绝对下限，避免把底噪当成首音。
    audible = energy_smooth[energy_smooth > 1e-6]
    if not audible.size:
        return None
    threshold = max(0.01, np.percentile(audible, 40) * 0.3)

    # 视频从首音附近开始时也要检查第一秒。用未平滑的帧确定起点，避免平滑
    # 窗口把后方声音提前扩散到静音区，只用平滑结果验证能量是否持续。
    min_frames = max(1, 1 + int((min_duration * sr - frame_size) / hop))
    for i in range(len(energy_smooth) - min_frames + 1):
        if energy[i] > threshold:
            segment = energy_smooth[i:i + min_frames]
            if np.mean(segment > threshold * 0.5) > 0.6:
                return (i * hop + frame_size / 2) / sr if i else 0.0
    return None


def _energy_envelope(audio, sr, frame_seconds=0.008):  # 8ms (原 20ms)，包络时间分辨率提升 2.5×
    """
    以 frame_seconds 秒为窗口提取 RMS 能量包络，用于粗粒度互相关。

    去直流并削波可降低键音尖峰的影响；抽样后的包络再标准化以消除整体音量差。
    返回 (标准化包络, 去直流并削波的波形, 每个包络采样间隔的音频采样点数)。
    """
    frame = max(1, int(sr * frame_seconds))
    centered = np.clip(audio - np.mean(audio), -0.50, 0.50)  # 放宽削波范围 (原 ±0.35)，保留更多动态
    # 只计算每隔一帧取样的窗口。边缘复制首尾值，偶数长度窗口向左多取一个点。
    power = np.pad(centered * centered, (frame // 2, (frame - 1) // 2), mode="edge")
    windows = np.lib.stride_tricks.sliding_window_view(power, frame)[::frame]
    envelope = np.sqrt(windows.mean(axis=1, dtype=np.float64).astype(power.dtype))
    return (envelope - np.mean(envelope)) / (np.std(envelope) + 1e-9), centered, frame


def _correlate(a, b, *, valid=False):
    """实信号互相关。细化只取 b 完全落在 a 内的部分，可省掉接近一半的 FFT 空间。"""
    length = len(a) if valid else len(a) + len(b) - 1
    size = 1 << (length - 1).bit_length()
    spectrum = np.fft.rfft(a, size)
    spectrum *= np.fft.rfft(b[::-1], size)
    start = len(b) - 1 if valid else 0
    return np.fft.irfft(spectrum, size)[start:length]


def _aligned_correlation(video, track, lag):
    """
    只比较指定 lag 下重叠区域的归一化点积，用作匹配置信度。

    lag 使用输入数组的采样点单位，正值表示 video 比 track 晚；两个输入
    可以是波形或包络，但必须使用相同时间分辨率。重叠不足两个点时返回 0。
    """
    if lag >= 0:
        size = min(len(video) - lag, len(track))
        left, right = video[lag:lag + size], track[:size]
    else:
        size = min(len(video), len(track) + lag)
        left, right = video[:size], track[-lag:-lag + size]
    if size < 2:
        return 0.0
    return float(np.dot(left, right) / (np.linalg.norm(left) * np.linalg.norm(right) + 1e-9))


def estimate_track_offset(video_audio, track_audio, sr, min_lag=-15.0, max_lag=45.0):  # 收紧搜索范围 (原 -30~60s)，减少假峰值
    """返回整曲匹配得到的 (视频时间减原曲时间, 包络相关置信度)。

    输入为同采样率单声道波形，搜索上下限和返回偏移均以秒计。先用能量包络
    找到粗位移，再在其附近用长波形细化到采样点；置信度保留粗匹配的指标。
    任一音轨缺失、短于十秒或搜索区间无候选点时返回 (None, 0.0)。
    """
    if video_audio is None or track_audio is None:
        return None, 0.0
    if min(len(video_audio), len(track_audio)) < sr * 10:
        return None, 0.0

    video_env, video_wave, hop = _energy_envelope(video_audio, sr)
    track_env, track_wave, _ = _energy_envelope(track_audio, sr)
    # full 互相关对两轨的每个相对位移打分，峰值对应的 lag 即粗对齐位移；
    # 正 lag 表示 video 里的同一事件比原曲出现得更晚（与偏移文件的正号含义一致）。
    correlations = _correlate(video_env, track_env)
    lags = np.arange(1 - len(track_env), len(video_env))
    envelope_rate = sr / hop
    valid = (lags >= min_lag * envelope_rate) & (lags <= max_lag * envelope_rate)
    if not np.any(valid):
        return None, 0.0
    valid_indices = np.flatnonzero(valid)
    best_index = valid_indices[np.argmax(correlations[valid])]
    coarse_lag = int(lags[best_index])
    confidence = _aligned_correlation(video_env, track_env, coarse_lag)

    # 将包络位移换成音频采样点，在粗结果附近 ±150 ms 做波形相关。
    # 只使用两轨共同覆盖且留有边距的片段，避免开头/结尾静音主导峰值。
    coarse_samples = int(round(coarse_lag * hop))
    radius = max(1, int(sr * 0.15))  # 搜索半径 150ms (原 80ms)，允许更大粗对齐误差
    margin = int(sr * 5)  # 首尾各跳 5s (原 10s)，用更多数据细化
    track_start = max(0, -coarse_samples) + margin
    track_end = min(len(track_wave), len(video_wave) - coarse_samples) - margin
    if track_end - track_start >= sr * 20:
        # 不限制细化片段长度 (原限 90s)，全量数据提高信噪比
        video_start = track_start + coarse_samples - radius
        video_end = track_end + coarse_samples + radius
        if video_start >= 0 and video_end <= len(video_wave):
            waveform_corr = _correlate(
                video_wave[video_start:video_end],
                track_wave[track_start:track_end],
                valid=True,
            )
            coarse_samples += int(np.argmax(waveform_corr)) - radius

    return coarse_samples / sr, confidence


def align_song(song_dir, song_id, diff_id=5, force=False, *,
               analysis: AnalysisContext | None = None):
    """对齐单曲单难度并保存秒级偏移；缺少必要输入或无法匹配时返回 None。

    analysis 可复用上游已经解析的歌曲和节奏事件，需对应当前难度。已有结果
    仅在指纹相同且未 force 时复用；整曲匹配不足时使用首个持续能量起点回退。
    """
    diff_name = DIFFICULTY_NAMES.get(diff_id, diff_id)
    video_name = find_preview_video(song_dir, diff_id)
    video_path = os.path.join(song_dir, video_name) if video_name else None
    maidata = os.path.join(song_dir, 'maidata.txt')
    track_path = os.path.join(song_dir, 'track.mp3')
    offset_file = offset_file_path(song_dir, diff_id)
    offset_file.parent.mkdir(parents=True, exist_ok=True)

    if not video_path:
        print(f'  [{song_id}] 无 {preview_video_candidates(diff_id)[0]}')
        return None
    if not os.path.exists(maidata):
        print(f'  [{song_id}] 无 maidata.txt')
        return None

    fingerprint, fingerprint_inputs = _alignment_fingerprint(
        maidata, video_path, track_path, diff_id,
    )
    if offset_file.is_file() and not force:
        existing_offset = _read_cached_alignment(offset_file, fingerprint)
        if existing_offset is not None:
            print(
                f'  [{song_id}] 音频输入未变化，复用偏移 '
                f'{existing_offset:+.4f}s',
            )
            return existing_offset
        print(f'  [{song_id}] 音频输入或对齐算法已变化，重新对齐')

    # 谱面首个音符时间 (相对谱面开始)
    song = analysis.song if analysis is not None else parse_maidata(maidata)
    if diff_id not in song.charts:
        print(f'  [{song_id}] 无难度 {diff_name}')
        return None
    ch = song.charts[diff_id]
    ev = analysis.events if analysis is not None else compute_rhythm_events(ch)
    if not ev:
        print(f'  [{song_id}] 无音符')
        return None
    first_note_time = ev[0]['time']  # 相对谱面开始
    first_offset = song.first_offset
    # 谱面首音符的绝对时间 (相对音源开头)
    first_note_abs = first_offset + first_note_time

    # 全曲波形统一使用 ALIGN_SAMPLE_RATE，兼顾采样精度与 FFT 的内存需求。
    print(f'  [{song_id}] 提取预览音轨...', end=' ', flush=True)
    v_audio, sr = extract_audio_mono(video_path, sr=ALIGN_SAMPLE_RATE)
    if v_audio is None:
        print('失败')
        return None
    print(f'✓ {len(v_audio)/sr:.1f}s')

    offset = None
    if os.path.exists(track_path):
        print(f'  [{song_id}] 提取原曲音轨...', end=' ', flush=True)
        track_audio, _ = extract_audio_mono(track_path, sr=sr)
        if track_audio is None:
            print('失败')
        else:
            print(f'✓ {len(track_audio)/sr:.1f}s')
            media_offset, confidence = estimate_track_offset(v_audio, track_audio, sr)
            if media_offset is not None:
                print(f'  [{song_id}] 整曲音频匹配: {media_offset:+.4f}s, 置信度 {confidence:.3f}')
                if confidence >= 0.15:  # 放宽置信度阈值 (原 0.20)，减少误拒绝
                    # media_offset 以原曲起点为基准；加上 &first 后才是播放器
                    # 所需的谱面起点偏移，即 video_time = chart_time + offset。
                    first_note_video_time = media_offset + first_note_abs
                    offset = first_note_video_time - first_note_time
                else:
                    print(f'  [{song_id}] 匹配置信度不足, 回退到首音检测')

    if offset is None:
        first_tap = detect_first_onset(v_audio, sr, min_duration=0.2)  # 更短的持续判定 (原 0.3s)
        if first_tap is None:
            print(f'  [{song_id}] 未检测到可用对齐点')
            return None
        offset = first_tap - first_note_time
        print(f'  [{song_id}] 首音回退: {first_tap:.3f}s, 谱面首音符: {first_note_abs:.3f}s')

    first_note_video_time = offset + first_note_time
    first_note_scroll_time = offset + first_note_time
    print(f'  [{song_id}] 视频首音到达判定线: {first_note_video_time:.4f}s')
    print(f'  [{song_id}] 滚动条首音经过圆圈: {first_note_scroll_time:.4f}s')
    print(f'  [{song_id}] VIDEO_OFFSET = {offset:+.3f}s')

    write_offset_file(offset_file, offset)
    _write_alignment_cache(offset_file, fingerprint, fingerprint_inputs)
    print(f'  [{song_id}] 已保存 {offset_file.relative_to(song_dir)}')
    return offset


def main():
    """按歌曲与难度批量对齐；单首失败继续处理，最终用非零退出码汇总失败。"""
    ap = argparse.ArgumentParser(description='音频自动对齐 (整曲相关匹配)')
    ap.add_argument('-i', '--input', default=None, help='歌曲根目录')
    ap.add_argument('-d', '--dir', default=None, help='只处理指定曲目名')
    ap.add_argument('-diff', '--difficulty', type=int, default=None,
                    help='难度 ID；不指定则默认只处理 MASTER/Re:MASTER')
    ap.add_argument('-f', '--force', action='store_true',
                    help='强制覆盖已有音频偏移')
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
    for sd, sid in songs:
        available_difficulties = [did for did in range(1, 8) if find_preview_video(sd, did)]
        difficulties = ([args.difficulty] if args.difficulty is not None else
                        default_target_difficulties(available_difficulties))
        if not difficulties:
            print(f'  [{sid}] 未发现谱面预览视频, 跳过')
            continue
        for difficulty in difficulties:
            try:
                result = align_song(sd, sid, difficulty, args.force)
                if result is None:
                    failures += 1
            except Exception as e:
                print(f'  [{sid}] {DIFFICULTY_NAMES.get(difficulty, difficulty)} ✗ {e}')
                failures += 1
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
