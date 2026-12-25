"""maimai 节奏分析实现包：谱面解析、节奏绘图、媒体对齐及本地 Web 管理。

子模块分工:
  simai_parser — 把 maidata.txt 的 simai 谱面体解析为 Note/Chart/SongData
  meter        — 四分拍拍号时间轴 (TimeSignature/MeterMap) 与人工配置读写
  difficulty   — 难度编号 <-> 名称/文件名前缀映射、产物目录路径约定
  sweeps       — 按拍位保存扫键修正，迁移旧标记
  sweep_marks  — 旧版 /S 标记谱面兼容、校验与重排
  init_meter   — 批量为歌曲生成默认 4/4 拍号文件的命令行入口
  song_library — 歌曲目录发现、安全命名与整理到统一 songs/ 库
  config       — CLI / Web / 发布共用的配置加载与校验

命令行工具使用 ``python -m mra.<模块>`` 启动；包入口不主动执行处理流程。
"""
