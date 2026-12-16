"""
难度标签定义与文件系统安全名称
================================
提供 maimai 谱面难度编号到可读名称的映射，以及文件名安全化处理
（尤其是 Re:MASTER 的多种别名）。其他模块统一通过此模块获取难度
名称与产物路径，避免在各处硬编码。

难度编号约定（与 simai 格式 &lv_N= 一致）:
  1 EASY / 2 BASIC / 3 ADVANCED / 4 EXPERT / 5 MASTER
  6 Re:MASTER / 7 UTOPIA

产物目录树（统一以 difficulty_output_dir 为根）:
  outputs/<难度前缀>/html/ 分析页  video/ 预览视频  sync/ 偏移文件
  meter/ 人工拍号  sweep/ 扫键标记  rhythm/ 节奏图  strip/ 长条图
  player/ 桌面播放器数据
旧版实现把产物直接放在歌曲目录下（如 <前缀>_preview.mp4），本模块仍
提供 legacy_difficulty_path / find_preview_video 兼容读取。
"""

from pathlib import Path
import re

# --- 难度编号 → 显示名称 ---
# 编号来自 simai 格式的 &lv_N= 字段，N 的取值范围 1-7
DIFFICULTY_NAMES = {
    1: "EASY",
    2: "BASIC",
    3: "ADVANCED",
    4: "EXPERT",
    5: "MASTER",
    6: "Re:MASTER",
    7: "UTOPIA",
}

# --- 难度编号 → 文件名安全前缀 ---
# Re:MASTER 在 Windows 文件名中不能用冒号(:)，所以单独处理为 "ReMASTER"
DIFFICULTY_FILE_STEMS = {
    **DIFFICULTY_NAMES,
    6: "ReMASTER",
}
# 默认进入节奏分析的难度：MASTER 与 Re:MASTER（多数分析/渲染管线以二者为目标）。
DEFAULT_ANALYSIS_DIFFICULTIES = (5, 6)
# 每首歌曲产物根目录名（位于歌曲目录之下，其下再按难度划分）。
OUTPUTS_DIR = "outputs"
MOVIE_COVER_SIZES = {"16x9": (1920, 1080), "4x3": (1440, 1080)}


def difficulty_name(difficulty_id: int, kind: str = "", slots=()) -> str:
    """返回难度编号的可读名称（如 5 → "MASTER"）"""
    if kind == "宴":
        # SimaiHub 用 5、6 两个槽位保存 BUDDY 左右谱，保留编号供播放器选轨。
        if difficulty_id in (5, 6) and 5 in slots and 6 in slots:
            return "左侧" if difficulty_id == 5 else "右侧"
        return "宴谱"
    return DIFFICULTY_NAMES.get(difficulty_id, f"D{difficulty_id}")


def difficulty_file_stem(difficulty_id: int) -> str:
    """返回难度编号的文件名安全前缀（如 6 → "ReMASTER"，不含冒号）"""
    return DIFFICULTY_FILE_STEMS.get(difficulty_id, f"D{difficulty_id}")


def difficulty_output_dir(song_dir: str | Path, difficulty_id: int) -> Path:
    """返回该难度的产物根目录：outputs/<难度>/"""
    return Path(song_dir) / OUTPUTS_DIR / difficulty_file_stem(difficulty_id)


def difficulty_output_path(song_dir: str | Path, difficulty_id: int,
                           category: str, filename: str) -> Path:
    """返回分类后的难度产物路径。"""
    return difficulty_output_dir(song_dir, difficulty_id) / category / filename


def analysis_html_path(song_dir: str | Path, difficulty_id: int) -> Path:
    """返回该难度分析页的标准位置，不在此处创建父目录。"""
    return difficulty_output_path(song_dir, difficulty_id, "html", "analysis.html")


def preview_video_path(song_dir: str | Path, difficulty_id: int, extension: str = ".mp4") -> Path:
    """构造新结构下的预览视频路径；extension 需包含开头的点。"""
    return difficulty_output_path(song_dir, difficulty_id, "video", f"preview{extension}")


def movie_path(song_dir: str | Path, difficulty: int, title: str,
               output_dir: str | Path | None = None, *, kind: str | None = None) -> Path:
    """卡片、桌面确认和录制进程使用同一套 SD/DX 及同名版本标识。"""
    from .song_library import chart_type, safe_folder_name

    folder = Path(song_dir)
    if kind is None:
        chart = folder / "maidata.txt"
        content = chart.read_text(encoding="utf-8-sig") if chart.is_file() else ""
        kind = chart_type(folder, content)
    title = title.strip() or folder.name
    # 同名目录由曲库整理和导入生成为「曲名 [DX] [原目录名]」或「曲名 [2]」。
    base = re.sub(r"\s*\[(?:DX|SD|标准)\]$", "", title, flags=re.I) or title
    prefix = safe_folder_name(base)
    suffix = folder.name[len(prefix):] if folder.name.casefold().startswith(prefix.casefold()) else ""
    versions = [v for v in re.findall(r"\[([^\[\]]+)\]", suffix)
                if v.casefold() not in {"dx", "sd", "标准", kind.casefold()}]
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", base)
    base = " ".join(base.split())[:70].strip(" .") or "未命名"
    tag = "SD" if kind == "标准" else kind
    label = f"{base} [{tag}]"
    if versions:
        label += f" [{' '.join(versions)[:36]}]"
    label = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", label)
    label = " ".join(label.split()).strip(" .")
    stem = f"UTAGE_{difficulty}" if kind == "宴" else difficulty_file_stem(difficulty)
    name = f"【maimai节奏解析】{label} {stem}.mp4"
    if output_dir is not None:
        return Path(output_dir) / name
    return difficulty_output_path(song_dir, difficulty, "movie", name)


def movie_cover_paths(movie: Path) -> dict[str, Path]:
    """封面跟随最终成片的文件名，包括同名版本和「保留两份」产生的编号。"""
    return {ratio: movie.with_name(f"{movie.stem}_封面_{ratio}.jpg") for ratio in MOVIE_COVER_SIZES}


def offset_file_path(song_dir: str | Path, difficulty_id: int) -> Path:
    """返回视频与谱面时间轴的偏移文件位置，文件内容以秒为单位。"""
    return difficulty_output_path(song_dir, difficulty_id, "sync", "offset.txt")


def meter_file_path(song_dir: str | Path, difficulty_id: int) -> Path:
    """返回人工维护的拍号变化文件路径。"""
    return difficulty_output_path(song_dir, difficulty_id, "meter", "meter.json")


def sweep_maidata_path(song_dir: str | Path, difficulty_id: int) -> Path:
    """旧版完整扫键谱，仅用于兼容读取与迁移。"""
    return difficulty_output_path(
        song_dir, difficulty_id, "sweep", "maidata_sweep.txt",
    )


def sweep_json_path(song_dir: str | Path, difficulty_id: int) -> Path:
    """当前难度的扫键修正，按四分拍位存储。"""
    return difficulty_output_path(song_dir, difficulty_id, "sweep", "sweep.json")


def sweep_source_path(song_dir: str | Path, difficulty_id: int) -> Path:
    """迁移后只追踪 JSON，保留在原处的旧谱不再影响缓存或编辑版本。"""
    path = sweep_json_path(song_dir, difficulty_id)
    if not path.is_file():
        legacy = sweep_maidata_path(song_dir, difficulty_id)
        if legacy.is_file():
            return legacy
    return path


def rhythm_svg_path(song_dir: str | Path, difficulty_id: int) -> Path:
    """返回完整节奏图 SVG 的统一路径。"""
    return difficulty_output_path(song_dir, difficulty_id, "rhythm", "rhythm.svg")


def rhythm_png_path(song_dir: str | Path, difficulty_id: int) -> Path:
    """返回折叠布局节奏图 PNG 的统一路径。"""
    return difficulty_output_path(song_dir, difficulty_id, "rhythm", "rhythm.png")


def strip_svg_path(song_dir: str | Path, difficulty_id: int) -> Path:
    """返回供分析页滚动显示的长条 SVG 路径。"""
    return difficulty_output_path(song_dir, difficulty_id, "strip", "strip.svg")


def strip_segment_base_path(song_dir: str | Path, difficulty_id: int) -> Path:
    """返回分段 SVG 的路径前缀，调用方继续拼接段编号及扩展名。"""
    return difficulty_output_path(song_dir, difficulty_id, "strip", "segments") / "strip"


def player_output_dir(song_dir: str | Path, difficulty_id: int) -> Path:
    """返回原生桌面播放器的数据目录，包含资源清单和可绘制场景。"""
    return difficulty_output_dir(song_dir, difficulty_id) / "player"


def player_manifest_path(song_dir: str | Path, difficulty_id: int) -> Path:
    """返回播放器清单路径，清单记录媒体引用、谱面信息与时间轴。"""
    return player_output_dir(song_dir, difficulty_id) / "manifest.json"


def player_scene_path(song_dir: str | Path, difficulty_id: int) -> Path:
    """返回播放器场景路径，场景保存与 SVG 共用的绘图图元。"""
    return player_output_dir(song_dir, difficulty_id) / "scene.json"


def legacy_difficulty_path(song_dir: str | Path, difficulty_id: int, suffix: str) -> Path:
    """返回旧版扁平产物路径，用于兼容和迁移。suffix 形如 '_preview.mp4'。"""
    return Path(song_dir) / f"{difficulty_file_stem(difficulty_id)}{suffix}"


def relative_asset_path(song_dir: str | Path, target: str | Path) -> str:
    """返回 target 相对歌曲目录的 POSIX 路径。"""
    return Path(target).relative_to(Path(song_dir)).as_posix()


def difficulty_file_aliases(difficulty_id: int) -> list[str]:
    """
    返回难度的所有可能文件名前缀。
    Re:MASTER (difficulty_id=6) 有 6 种常见写法：
    "ReMASTER", "REMASTER", "Re-MASTER", "Re_MASTER", "Re MASTER", "Re：MASTER"
    其他难度只返回标准前缀。
    """
    stem = difficulty_file_stem(difficulty_id)
    if difficulty_id != 6:
        return [stem]
    return [stem, "REMASTER", "Re-MASTER", "Re_MASTER", "Re MASTER", "Re：MASTER"]


def default_target_difficulties(existing_difficulties) -> list[int]:
    """去重并规范化难度编号，优先处理 5/6；两者都不存在时回退到全部难度。"""
    existing = sorted({int(difficulty) for difficulty in existing_difficulties})
    preferred = [difficulty for difficulty in DEFAULT_ANALYSIS_DIFFICULTIES if difficulty in existing]
    return preferred or existing


def preview_video_candidates(difficulty_id: int) -> list[str]:
    """
    返回该难度的预览视频候选文件名列表。
    支持 .mp4 / .webm / .mkv 三种扩展名，覆盖所有别名。
    """
    extensions = (".mp4", ".webm", ".mkv")
    new_candidates = [
        (Path(OUTPUTS_DIR) / difficulty_file_stem(difficulty_id) / "video" /
         f"preview{extension}").as_posix()
        for extension in extensions
    ]
    legacy_candidates = [
        f"{alias}_preview{extension}"
        for alias in difficulty_file_aliases(difficulty_id)
        for extension in extensions
    ]
    return new_candidates + legacy_candidates


def _normalized_asset_name(name: str) -> str:
    """
    将文件名归一化：只保留字母数字字符并转为小写。
    用于宽松匹配：忽略空格、标点及大小写差异；字母数字字符本身不做全半角转换。
    """
    return "".join(char.casefold() for char in name if char.isalnum())


def find_preview_video(song_dir: str, difficulty_id: int) -> str | None:
    """
    在歌曲目录中查找预览视频文件的实际文件名。
    先精确匹配候选名，再通过归一化(只保留字母数字)宽松匹配。
    返回相对歌曲目录的 POSIX 路径（旧结构下即文件名），未找到时返回 None。
    """
    directory = Path(song_dir)
    if not directory.is_dir():
        return None

    # 第一轮：新目录结构精确匹配
    candidates = preview_video_candidates(difficulty_id)
    for candidate in candidates:
        path = directory / candidate
        if path.is_file():
            return path.relative_to(directory).as_posix()

    # 第二轮：旧目录结构精确匹配（大小写不敏感）
    legacy_candidates = [Path(candidate).name for candidate in candidates if "/" not in candidate]
    files = {path.name.casefold(): path.name for path in directory.iterdir() if path.is_file()}
    for candidate in legacy_candidates:
        match = files.get(candidate.casefold())
        if match:
            return match

    # 第三轮：旧目录结构宽松匹配（忽略所有非字母数字字符）
    normalized = {_normalized_asset_name(name) for name in legacy_candidates}
    for path in directory.iterdir():
        if path.is_file() and _normalized_asset_name(path.name) in normalized:
            return path.name
    return None
