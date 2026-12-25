"""
歌曲库发现与目录整理
=====================
自动扫描歌曲目录，将含 maidata.txt 的文件夹整理到统一的 songs/ 库中。
提供 find_song_dirs() 和 discover_song_folders() 两个接口，
供其他模块 (visualize.py / make_html.py / etc.) 调用。

关键行为（调用前须知）:
  - discover_song_folders 不是只读查询：扫描项目根时会重命名/移动散落的
    歌曲目录到 songs/ 下，并处理重名（加 "[原名 N]" 后缀）。
  - 目录名取 maidata 曲名安全化后的结果；DX 曲目（含 Touch/烟花音符）
    会在标题上追加 "[DX]"。
  - selector 依次按 目录名/旧名/完整路径 的子串、再按 曲名 精确匹配筛选。

对外接口:
  find_song_dirs()         -> [(绝对目录, 当前目录名)]，供旧 CLI 脚本使用
  discover_song_folders()  -> [SongFolder]，保留 previous_name 便于找回旧名
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from .simai_parser import NoteType, parse_maidata


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SONGS_DIR_NAME = "songs"  # 默认歌曲库目录名


def song_files(directory: Path) -> dict[str, os.DirEntry[str]]:
    """一次枚举获取歌曲文件。Windows 的目录项已包含大小、修改时间等信息。"""
    with os.scandir(directory) as entries:
        return {entry.name.casefold(): entry for entry in entries if entry.is_file()}


# Windows 文件名不允许的字符 → 全角替换
_WINDOWS_REPLACEMENTS = str.maketrans({
    '<': '＜', '>': '＞', ':': '：', '"': '＂', '/': '／',
    '\\': '＼', '|': '｜', '?': '？', '*': '＊',
})
# Windows 保留设备名 (不能作为文件/文件夹名)
_WINDOWS_RESERVED_NAMES = {
    'CON', 'PRN', 'AUX', 'NUL',
    *(f'COM{i}' for i in range(1, 10)),
    *(f'LPT{i}' for i in range(1, 10)),
}


@dataclass(frozen=True)
class SongFolder:
    """整理后的目录信息；保留旧名称，使本轮仍可用用户原先的选择找到歌曲。

    三个字段均为只读；previous_name 在目录被改名/加冲突后缀后仍能回指
    用户当初输入的原始文件夹名，用于后续 selector 的宽松匹配。
    """
    path: Path               # 目录路径
    title: str               # 曲名 (从 maidata.txt 读取)
    previous_name: str       # 重命名前的目录名


def safe_folder_name(title: str, fallback: str = "untitled") -> str:
    """
    将曲名转为 Windows 安全的文件夹名。
    - 移除控制字符
    - 特殊符号转为全角
    - 避免保留设备名
    """
    name = re.sub(r'[\x00-\x1f]', '', (title or '').strip())
    name = name.translate(_WINDOWS_REPLACEMENTS).rstrip(' .')
    if not name:
        name = fallback
    if name.split('.', 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
        name = f'_{name}'
    # 控制单层名称长度，为后续添加难度、分类目录和文件名留下空间。
    return name[:180].rstrip(' .') or fallback


def maidata_field(content: str, name: str, default: str = "") -> str:
    """提取行首 &name= 头字段并去除两端空白；不存在时使用调用方默认值。"""
    match = re.search(
        rf"^&{re.escape(name)}=(.*)$",
        content,
        flags=re.MULTILINE,
    )
    return match.group(1).strip() if match else default


def chart_type(song_dir: Path, content: str) -> str:
    """曲库中同名的两套谱面共用标题，优先按转换器写入的谱面编号区分。"""
    # 宴谱也可能含触摸音符，不能据此归入 DX。
    if maidata_field(content, "genreid") == "107" or maidata_field(content, "genre") == "宴会場":
        return "宴"
    short_id = maidata_field(content, "shortid")
    if short_id.isdecimal() and len(short_id) <= 6:
        number = int(short_id)
        if 0 < number < 20_000:
            return "DX" if number >= 10_000 else "标准"
    # 旧曲包及重名目录（如「曲名 [DX] [原目录名]」）可能没有编号。
    if "[dx]" in song_dir.name.casefold() or "[dx]" in maidata_field(content, "title").casefold():
        return "DX"
    # 未整理的曲包可能连目录标记也没有。只在谱面正文中检查触摸和 EX 音符。
    for field in re.split(r"^&", content, flags=re.MULTILINE):
        if field.startswith("inote_"):
            notes = re.sub(r"\|\|.*", "", field.partition("=")[2])
            if re.search(r"(?:^|[,/})\s`])(?:[ABDE][1-8]|C(?![A-Z])|[1-8]b?x)", notes):
                return "DX"
    return "标准"


def _is_dx_chart(song) -> bool:
    """
    按谱面内容判断是否为 DX 曲目。
    规则:
    - 只要任一难度出现 touch / touch hold / 烟花触摸(保护套 tap) 即视为 DX
    """
    for chart in song.charts.values():
        for note in chart.notes:
            if note.note_type in {NoteType.TOUCH, NoteType.TOUCH_HOLD}:
                return True
            if note.is_firework:
                return True
    return False


def _song_title(song_dir: Path) -> str:
    """从 maidata.txt 读取曲名，并按谱面特征补 DX 后缀。"""
    song = parse_maidata(str(song_dir / 'maidata.txt'))
    title = song.title.strip() or song_dir.name
    if _is_dx_chart(song) and not title.endswith('[DX]'):
        title = f'{title} [DX]'
    return title


def _is_song_dir(path: Path) -> bool:
    """判断目录是否包含 maidata.txt"""
    return path.is_dir() and (path / 'maidata.txt').is_file()


def _unique_destination(library_dir: Path, desired_name: str,
                        source_name: str) -> Path:
    """
    处理重名冲突: 如果目标文件夹已存在，自动加后缀 [原名] 或 [原名 N]。

    命名序列: "目标名" -> "目标名 [原目录名]" -> "目标名 [原目录名 2]"...
    这样目录名中同时保留目标名与来源名，重复扫描时可借此识别"这就是上次
    改过名的同款歌曲"而不再追加后缀（配合 _organize_song 的幂等判断）。
    """
    destination = library_dir / desired_name
    if not destination.exists():
        return destination

    # 来源目录名本身就像冲突产物（形如 "X [Y]"）：原样复用可避免二次改名。
    collision_prefix = f'{desired_name} ['
    if source_name.startswith(collision_prefix) and source_name.endswith(']'):
        return library_dir / source_name

    suffix = safe_folder_name(source_name, 'duplicate')
    destination = library_dir / f'{desired_name} [{suffix}]'
    if not destination.exists():
        return destination

    index = 2
    while (library_dir / f'{desired_name} [{suffix} {index}]').exists():
        index += 1
    return library_dir / f'{desired_name} [{suffix} {index}]'


def _organize_song(source: Path, library_dir: Path) -> SongFolder:
    """
    整理单首歌曲: 如果目录名不同于安全化的曲名，自动重命名并移到 songs/ 库。

    已就位（父目录正确且名字就是期望名）或已是稳定的冲突后缀目录时不动；
    否则经 _unique_destination 计算目标并执行一次原子 rename。此函数会被
    discover_song_folders 对每个候选调用，是目录迁移/改名发生的唯一地点。
    """
    source = source.resolve()
    library_dir = library_dir.resolve()
    previous_name = source.name
    title = _song_title(source)
    desired_name = safe_folder_name(title, previous_name)

    # 已在正确位置且名称正确 → 无需操作
    if source.parent == library_dir and source.name == desired_name:
        return SongFolder(source, title, previous_name)

    # 稳定态判断: 目录名形如 "期望名 […]" 且库内已存在裸期望名目录，
    # 说明它正是上次冲突重命名的产物，直接认领，避免重复扫描继续追加后缀。
    if (source.parent == library_dir and source.name.startswith(f'{desired_name} [')
            and source.name.endswith(']') and (library_dir / desired_name).exists()):
        # 已添加过重名后缀的目录保持稳定，重复扫描不会不断追加后缀。
        return SongFolder(source, title, previous_name)

    destination = _unique_destination(library_dir, desired_name, previous_name)
    if destination != source:
        source.rename(destination)
        print(f'  整理歌曲目录: {previous_name} -> {destination.name}')
    return SongFolder(destination, title, previous_name)


def discover_song_folders(base_dir: str | Path, selector: str | None = None,
                          project_root: str | Path | None = None) -> list[SongFolder]:
    """发现并整理歌曲，再按目录名、旧名称、完整路径或曲名筛选。

    base_dir 可以是单首歌、项目根目录或外部歌曲库；只有扫描项目根目录时，
    才将散落的旧歌曲目录迁入 songs/。其他库在选定的库目录内按曲名整理。
    注意此函数会重命名目录，且整理发生在 selector 筛选之前，并非只读查询。
    """
    base = Path(base_dir).resolve()
    root = Path(project_root).resolve() if project_root else PROJECT_ROOT
    if not base.is_dir():
        return []

    # 三种输入形态，决定"候选目录"与"整理目标库"分别是什么：
    # 1) base 本身是一首歌 -> 整理进其父目录（父目录视为库）；
    # 2) base 是项目根    -> 把根下散落的旧歌曲目录迁入 songs/ 一起整理；
    # 3) base 是外部库目录 -> 若其下已有 songs/ 子库则用子库，否则原地整理。
    if _is_song_dir(base):
        library_dir = base.parent
        candidates = [base]
    elif base == root:
        library_dir = root / SONGS_DIR_NAME
        library_dir.mkdir(exist_ok=True)
        # 迁移只在扫描项目根时发生；legacy 是根下旧歌目录（排除库本身）。
        legacy = [entry for entry in base.iterdir()
                  if entry != library_dir and _is_song_dir(entry)]
        current = [entry for entry in library_dir.iterdir() if _is_song_dir(entry)]
        candidates = legacy + current
    else:
        nested_library = base / SONGS_DIR_NAME
        library_dir = nested_library if nested_library.is_dir() else base
        candidates = [entry for entry in library_dir.iterdir() if _is_song_dir(entry)]

    # 统一排序后逐个整理：排序保证每次扫描的处理顺序确定、输出稳定。
    organized = []
    for candidate in sorted(candidates, key=lambda path: path.name.casefold()):
        organized.append(_organize_song(candidate, library_dir))

    # selector 筛选: 先按 新目录名/旧目录名/完整路径 的子串(不区分大小写)
    # 找命中；一个都没有命中时退而按曲名做精确匹配——防止输入了曲名却误
    # 当成路径子串时全部落空（例如曲名并非目录名的前缀）。
    if selector:
        wanted = selector.casefold()
        directory_matches = [
            song for song in organized
            if wanted in {
                song.path.name.casefold(),
                song.previous_name.casefold(),
                str(song.path).casefold(),
            }
        ]
        if directory_matches:
            organized = directory_matches
        else:
            organized = [
                song for song in organized
                if wanted == song.title.casefold()
            ]
    return sorted(organized, key=lambda song: song.path.name.casefold())


def find_song_dirs(base_dir: str | Path, selector: str | None = None,
                   project_root: str | Path | None = None) -> list[tuple[str, str]]:
    """将整理结果转换为旧处理脚本使用的 (绝对目录字符串, 当前目录名) 列表。"""
    return [(str(song.path), song.path.name) for song in discover_song_folders(
        base_dir, selector=selector, project_root=project_root
    )]
