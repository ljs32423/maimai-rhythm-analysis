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
- `qml/LibraryPage.qml` 使用 GridView 复用可见区域附近的卡片，`LibraryChoice.qml` 和 `LibraryFilters.qml` 提供版本、排序和组合筛选控件。`mra/desktop/library.py` 根据曲库生成版本与分类选项，对检索结果排序，并为打开歌曲和批量导出选取匹配谱面。`preferences.py` 按曲库保存收藏、近期记录、小节书签和播放设置。
- `Player.qml`、`AnalysisControls.qml` 组织谱面、曲目信息和播放控件。`PreviewMenu.qml` 提供附加播放选项，`NavigationPopup.qml` 支持按小节、变速点、扫键起点和书签定位。
- `mra/desktop/workspace.py` 负责后台扫描与导入、谱面缓存与加载、节奏条扫键编辑和单曲导出。`batch.py`、`qml/BatchDialog.qml` 管理多谱面选择、顺序导出、停止与重试，两种导出共用 `web_jobs.JobManager`。
- `mra/desktop/song_import.py`：递归查找曲包内的歌曲，按谱面和音频内容去重，复制素材及人工拍号、扫键文件
- `mra/web_app.py` 中的 `_SongCatalogIndex` 由桌面版和网页版共用。内存和临时目录中的 JSON 缓存保存歌曲卡片、谱面及封面的文件大小和修改时间。导入歌曲或曲库目录变动后只重新解析有变化的歌曲，点击「刷新歌曲」可强制重读全部谱面。
- `mra/sweeps.py` 按原始四分拍位叠加人工修正，桌面编辑、Web 工作区、分析缓存和视频导出都使用同一份 `sweep.json`。`sweep_marks.py` 负责旧版 `/S` 文件的无损迁移与旧接口兼容。
- `mra/analysis_layout.py` 提供播放页的两栏布局、曲目信息及难度配色。单曲和批量导出都使用同一个 `Player.qml`，全屏显示尺寸和节奏条受窗口逻辑高度、显示缩放及轨道比例控制。
- 桌面导出入口是 `mra/movie_job.py`。`movie_render.py` 调用 MajdataViewX 按导出帧率离线生成临时圆盘视频，用连续时码定位歌曲零点。`export_movie.py` 按帧序号同步圆盘和节奏条，任务结束后自动清理临时文件。`movie_capture.py` 保留实时取帧接口，供开发者手动调用。
- `desktop/recording.py` 管理独立的 F11 窗口与 `VideoOutput`。窗口不获取焦点，也不接收输入。`desktop/window_capture.py` 通过 Qt Quick 的渲染信号和 Direct3D 11 交换链异步读取整窗画面。缺少相应硬件支持时用 `grabWindow()` 兼容取帧。
- `desktop/qml/MovieSettingsDialog.qml` 提供单首和批量共用的导出设置。`movie_settings.py` 校验参数并计算节奏条比例及成片尺寸。`desktop/preferences.py` 按曲库保存设置，任务启动时由 `web_jobs.py` 传入导出进程。
- `movie_audio.py` 按选定键音音量混合原曲和键音。`export_movie.py` 将整窗像素和音轨送入 FFmpeg，适配输出尺寸并校验 MP4。封面独立使用 `movie_strip.py` 生成节奏条选段。
- `mra/rhythm_complexity.py` 遍历当前难度已合并同时押的落键点，按四分拍比较五拍内的时值分布、相邻时值组合和条件熵、连音切换、切分与密度。自动选取最高分片段，手动选取则按谱面秒数吸附到最近的落键点。
- `qml/CoverPicker.qml` 和 `desktop/cover_preview.py` 预览五拍，和 `MovieStrip.cover_frame()` 共用 `cover_strip_image()`。桌面版将手选起点按曲库、歌曲和难度存入 `preferences.py` 管理的个人记录，启动单曲和批量任务时将起点传给导出进程。两种封面共用同一张节奏条。
- `mra/movie_cover.py` 将原曲绘、谱面信息和节奏条排成 16:9、4:3 两张 JPG。`difficulty.movie_cover_paths()` 从最终视频名生成配套路径。`--covers-only` 可独立制作封面。
- `mra/desktop/live.py`、`viewer_session.py` 和 `thumbnail.py` 管理实时播放、MajdataViewX 会话和 Windows DWM 窗口合成。`playfield.py` 为 DWM 和本地视频提供同一圆形遮罩。实时预览通过第二层静态缩略图遮住四角，源窗口保留校时所需的时间码。
- `mra/majdata_runtime.py` 为桌面实时预览、视频导出和打包准备同一版本的 MajdataViewX，完整包只读取随附的播放器。
- `mra/strip_sizing.py` 提供桌面、网页预览和成片共用的轨道高度参数。节奏点外径和拍距只随轨道高度等比缩放。BPM 与倍速影响滚动速度，连续十六分音符保持相切。
- `mra/desktop/strip.py` 在工作线程为节奏条建立横向索引，按视口创建矢量路径并分段缓存。播放时平移整层，BPM 和判定圈独立绘制。滚动与点击定位使用真实拍位，静态折叠谱使用排版拍位。
- 桌面练习与导出共用 `movie_audio.py` 的键音事件表。启用键音时，`viewer_session.py` 按曲目、谱面和倍速缓存临时 WAV，关闭 MajdataViewX 单独触发的键音。变速只预先伸缩键音波形，播放时由播放器统一改变音轨速度。关闭键音直接播放原曲。后台心跳低频读取圆盘时码，`viewer_clock.py` 在两次采样确认偏差后平滑修正节奏条。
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
