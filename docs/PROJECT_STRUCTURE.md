# 项目结构

当前目录按下面几类理解：

## 根目录

- `README.md`
- `requirements.txt`
- `requirements-runtime.txt`
- `config.example.json`
- `web_app.py`
- `songs/`
- `tests/`
- `docs/`
- `tools/`
- `mra/`

根目录只保留 `web_app.py` 作为便捷入口；其他命令行工具统一通过
`python -m mra.<模块>` 运行。

## mra/

实际实现代码都在 `mra/`：

- `mra/desktop/`：PySide6 原生界面，`qml/Main.qml` 管理卡片曲库和分析页面之间的导航
- `qml/Main.qml` 统一绘制纯黑背景。`GlassBackdrop.qml` 仅在打开弹窗时取静态快照，分析页只取右侧控件，避免读取谱面和节奏条。`GlassPane.qml` 负责折射和高光，`GlassPopup.qml` 统一弹窗外观，`Artwork.qml` 显示封面。软件渲染或选择轻量模式时使用普通 Qt Quick 控件。
- `qml/shaders/` 同时保存 GLSL 源码和预编译的 `.qsb`。修改 `.frag` 后在仓库根目录运行 `python tools/build_shaders.py` 并一同提交生成文件。使用 `requirements-runtime.txt` 锁定版本的 PySide6 时，可运行 `python tools/build_shaders.py --check` 检查两者是否一致。
- `qml/LibraryPage.qml`、`LibraryFilters.qml` 和 `mra/desktop/library.py` 负责卡片、组合检索、筛选与分页。`preferences.py` 按曲库保存收藏、近期记录、小节书签和播放设置。
- `Player.qml`、`AnalysisControls.qml` 组织谱面、曲目信息和播放控件。`PreviewMenu.qml` 提供附加播放选项，`NavigationPopup.qml` 支持按小节、变速点、扫键起点和书签定位。
- `mra/desktop/workspace.py` 负责后台扫描与导入、谱面缓存与加载、节奏条扫键编辑和单曲导出。`batch.py`、`qml/BatchDialog.qml` 管理多谱面选择、顺序录制、停止与重试，两种导出共用 `web_jobs.JobManager`。
- `mra/desktop/song_import.py`：递归查找曲包内的歌曲，按谱面和音频内容去重，复制素材及人工拍号、扫键文件
- `mra/web_app.py` 中的 `_SongCatalogIndex` 由桌面版和网页版共用。内存和临时目录中的 JSON 缓存保存歌曲卡片、谱面及封面的文件大小和修改时间。导入歌曲或曲库目录变动后只重新解析有变化的歌曲，点击「刷新歌曲」可强制重读全部谱面。
- `mra/sweeps.py` 按原始四分拍位叠加人工修正，桌面编辑、Web 工作区、分析缓存和视频导出都使用同一份 `sweep.json`。`sweep_marks.py` 负责旧版 `/S` 文件的无损迁移与旧接口兼容。
- `mra/analysis_layout.py` 提供分析页和视频共用的两栏布局、曲目信息及难度配色。`mra/movie_panel.py` 缓存玻璃卡片与封面，只按时码刷新读数和进度。
- 桌面导出入口是 `mra/movie_job.py`。`movie_capture.py` 通过 Windows Graphics Capture 采集本次启动的实时圆盘，按音轨时码选帧后再由合成器裁切圆形游玩区。`movie_audio.py` 混合原曲和键音。`export_movie.py` 将圆盘、`movie_strip.py` 的节奏条和 `movie_panel.py` 的曲目信息逐帧送入 FFmpeg，直接编码为 1080p60 的 MP4。
- `mra/movie_cover.py` 将原曲绘、谱面信息和 `MovieStrip.cover_frame()` 选取的真实节奏片段排成 16:9、4:3 两张 JPG。`difficulty.movie_cover_paths()` 从最终视频名生成配套路径。`--covers-only` 可独立制作封面。
- `mra/desktop/live.py`、`viewer_session.py` 和 `thumbnail.py` 管理实时播放、MajdataViewX 会话和 Windows DWM 窗口合成。`playfield.py` 为 DWM 和本地视频提供同一圆形遮罩。实时预览通过第二层静态缩略图遮住四角，源窗口保留校时所需的时间码。
- `mra/majdata_runtime.py` 为桌面实时预览、视频导出和打包准备同一版本的 MajdataViewX，完整包只读取随附的播放器。
- `mra/strip_sizing.py` 提供桌面、网页预览和成片共用的轨道高度、滚速上限和预读时间参数。按谱面最高 BPM 与当前倍速计算拍距，音符外径和拍距等比缩放。切换谱面、倍速或窗口布局时重新计算，播放中经过变速点时沿用同一拍距。
- `mra/desktop/strip.py` 在工作线程为节奏条建立横向索引，按视口创建矢量路径并分段缓存。播放时平移整层，BPM 和判定圈独立绘制。滚动与点击定位使用真实拍位，静态折叠谱使用排版拍位。实时预览的音频和键音由 MajdataViewX 播放。
- `mra/desktop_backend.py`、`mra/export_player.py`：分析子进程、共享内存场景和 JSON 导出
- `mra/run_all.py`
- `mra/build_cache.py`
- `mra/visualize.py`
- `mra/render_preview.py`
- `mra/align_audio.py`
- `mra/make_html.py`
- `mra/simai_parser.py`
- `mra/difficulty.py`
- `mra/song_library.py`
- `mra/config.py`
- `mra/ffmpeg_capabilities.py`
- `mra/web_jobs.py`
- `mra/web_app.py`
- `mra/web/`：本地 Web 应用的 HTML、CSS 和 JavaScript

现在统一使用模块方式运行：

```powershell
python -m mra.desktop
python -m mra.movie_job --song-dir "songs/39" --difficulty 5
python -m mra.run_all
python -m mra.visualize -d "Song Name"
python -m mra.render_preview -d "Song Name"
python -m mra.align_audio -d "Song Name"
python -m mra.make_html -d "Song Name"
python -m mra.web_app
```

## docs/

- `PROJECT_STRUCTURE.md`：当前这份结构说明
- `项目记忆.md`：项目说明/历史记录类文档

## songs/

本地歌曲库，不提交到 Git。每首歌一个目录，目录内同时放：

- 原始输入：`maidata.txt`、`track.mp3`、`pv.mp4`、`bg.png`
- 生成结果：`outputs/`

## tests/

Python 自动化测试。

## tools/

- `src/majdata_bridge/`：MajdataBridge 的 C# 源码
- `build_desktop_launcher.ps1`：编译 `src/desktop_launcher/` 中的无控制台启动器
- `build_runtime.ps1`：下载并组装固定版本的嵌入式 Python
- `build_release.ps1`：打包无需安装 Python 的完整发布包
- `build_single_exe.ps1`：校验完整发布包并封装为 Windows x64 单文件版 `节奏分析.exe`
- `smoke_test_release.ps1`：检查完整发布包的内置运行环境

## .tools/

源码版使用 `.tools/majdataviewx/6.0.0/`。若原目录还带有编辑器，程序会在同级的 `6.0.0-player/` 中单独准备播放器。可通过 `MAJDATA_HOME` 指定已有的播放器目录。

运行 `python -m mra.majdata_runtime` 可提前准备依赖。离线时可将官方 `MajdataX-v6.0.0-hotfix.zip` 保存为 `.tools/downloads/MajdataViewX-6.0.0.zip` 并加上 `--offline`。压缩包通过 SHA-256 校验后才会解压。

## 清理原则

Python 实现统一放在 `mra/`，根目录只保留薄 Python 入口脚本，方便直接运行：

- 运行时统一使用 `python -m mra.xxx`
- 测试直接针对 `mra/` 里的实现模块
- 不在仓库中保留 release 构建产物或压缩包
