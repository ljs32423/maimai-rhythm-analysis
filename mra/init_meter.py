"""为每个目标难度初始化默认 4/4 拍号文件（命令行入口）。

本模块是"人工拍号"工作流的第一步：拍号由人工后续编辑，因此这里只负责
补建一个可编辑的默认文件，绝不覆盖已经存在的 meter.json。难度选择规则:
  - 不传 --difficulty 时按 default_target_difficulties 取默认分析难度；
  - 显式指定难度时只处理源谱面中确实存在的难度；
  - 默认 4/4 是人工编辑的起点（之后可用 --dir 逐个歌曲、--diff 指定难度）。

调用链: main() -> find_song_dirs() 定位歌曲 -> process_song() 对每个目标
难度调用 ensure_meter_file()（后者见 meter 模块，负责读写与兜底展开）。
"""
import argparse
import os
import sys

from .difficulty import DIFFICULTY_NAMES, default_target_difficulties, meter_file_path
from .meter import ensure_meter_file
from .simai_parser import parse_maidata
from .song_library import PROJECT_ROOT, find_song_dirs


def process_song(song_dir, difficulties=None):
    """为目标难度补建默认 4/4 配置，保留人工维护的已有文件。

    difficulties 为 None 时采用项目默认难度规则，显式列表只处理谱面中存在
    的难度。这里只读取谱面以确定难度，不分析音频或音符来推断实际拍号。

    副作用：可能新建 meter.json（原子写入，见 ensure_meter_file），并对
    每个目标难度打印处理结果与控制台路径。已存在文件的难度不会被动过。
    """
    song = parse_maidata(os.path.join(song_dir, "maidata.txt"))
    # 过滤出实际要处理的难度：要么走默认规则，要么与源谱面难度求交集，
    # 避免为谱面中不存在的难度生成无意义的默认文件。
    selected = (default_target_difficulties(song.charts) if difficulties is None
                else [difficulty for difficulty in difficulties if difficulty in song.charts])
    for difficulty in selected:
        output = meter_file_path(song_dir, difficulty)
        if output.is_file():
            # 先查再建：人工拍号是唯一真值，重复运行不应覆盖人工编辑。
            action = "已有拍号文件，跳过"
        else:
            ensure_meter_file(song_dir, difficulty)
            action = "已生成默认 4/4"
        print(f"  {DIFFICULTY_NAMES.get(difficulty, difficulty)}: {action}")
        print(f"    -> {output}")


def main():
    """按命令行选择发现歌曲并初始化拍号；没有匹配歌曲时返回非零退出码。

    参数说明: -i 指定扫描根（默认项目根），-d 只处理名称匹配的曲目，
    -diff 限定难度 ID（省略则用默认难度规则）。返回 0=成功, 1=无匹配歌曲，
    使批处理脚本能据此判断是否真的处理到了目标。
    """
    parser = argparse.ArgumentParser(description="生成默认 4/4 拍号文件")
    parser.add_argument("-i", "--input", default=None, help="歌曲根目录")
    parser.add_argument("-d", "--dir", default=None, help="只处理指定曲目名")
    parser.add_argument("-diff", "--difficulty", type=int, default=None, help="难度 ID")
    args = parser.parse_args()
    # 未给根目录时退回项目根；find_song_dirs 内部还会把散落目录整理进 songs/。
    base_dir = os.path.abspath(args.input) if args.input else str(PROJECT_ROOT)
    songs = find_song_dirs(base_dir, args.dir)
    if not songs:
        print(f"在 {base_dir} 下未找到含 maidata.txt 的目录")
        return 1
    for song_dir, song_id in songs:
        print(f"[{song_id}] 拍号文件")
        process_song(song_dir, [args.difficulty] if args.difficulty is not None else None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
