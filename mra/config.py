"""统一命令行、本地 Web 应用和发布启动器使用的配置。

读取时将用户字段递归合并到默认值并规范化类型；非法配置回退到完整默认值，
同时返回可展示的警告。保存前重新校验，防止部分非法内容覆盖可用配置。
"""
from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path
from typing import Any

from .song_library import PROJECT_ROOT


CONFIG_VERSION = 1
# 端口 0 交由系统分配空闲端口；相对歌曲路径始终以项目目录为基准。
# 这份默认值是所有配置的"基座"：读取时把用户 JSON 递归合并进来，
# 合并前必须深拷贝（_merge_dict），避免校验过程污染共享默认对象。
DEFAULT_CONFIG: dict[str, Any] = {
    "version": CONFIG_VERSION,
    # songs_root: 歌曲库目录；相对路径最终以项目根为基准解析
    "songs_root": "songs",
    # encoder: 交给 ffmpeg 的编码器名；auto 表示启动时按本机硬件探测
    "encoder": "auto",
    "recording": {
        # 录屏分辨率/帧率（像素、每秒帧数），由 validate_config 限定范围
        "width": 2560,
        "height": 1440,
        "fps": 60,
        # quality: 画质档位，取值见 VALID_QUALITIES，由录制实现解释
        "quality": "high",
    },
    "web": {
        # host: 只允许回环地址，防止 Web 服务暴露给局域网其他机器
        "host": "127.0.0.1",
        # port: 0 表示让操作系统分配一个空闲端口
        "port": 0,
        # open_browser: Web 启动成功后自动用默认浏览器打开页面
        "open_browser": True,
    },
}
# ffmpeg 编码器白名单：auto=探测，h264_nvenc/qsv/amf 分别是 NVIDIA /
# Intel / AMD 的硬件编码，libx264 是纯软件编码（兼容性最好但较慢）。
VALID_ENCODERS = {"auto", "h264_nvenc", "h264_qsv", "h264_amf", "libx264"}
# 录制画质档位名（含义由实际编码参数映射决定，见录制模块）。
VALID_QUALITIES = {"balanced", "high", "maximum"}


class ConfigError(ValueError):
    """配置字段不符合应用约束时抛出，消息可直接用于界面提示。"""


def config_path() -> Path:
    """返回配置文件位置：优先使用 MRA_CONFIG 指定的位置，否则读取项目根目录 config.json。

    环境变量覆盖主要服务于测试与部署场景（如把配置放到系统数据目录），
    返回值会展开 ~ 并解析为绝对路径，避免调用方受当前工作目录影响。
    """
    override = os.environ.get("MRA_CONFIG")
    return Path(override).expanduser().resolve() if override else PROJECT_ROOT / "config.json"


def _merge_dict(base: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    """递归合并配置字典，深拷贝默认值，避免后续校验污染共享默认配置。"""
    result = deepcopy(base)
    for key, value in incoming.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge_dict(result[key], value)
        else:
            result[key] = value
    return result


def validate_config(data: dict[str, Any]) -> dict[str, Any]:
    """返回补全且规范化的配置；检查路径、编码器、录制范围和本机监听地址。

    此处只验证配置值，不检查歌曲目录是否存在，也不探测硬件编码能力。
    """
    if not isinstance(data, dict):
        raise ConfigError("配置根节点必须是 JSON 对象")
    merged = _merge_dict(DEFAULT_CONFIG, data)

    songs_root = merged.get("songs_root")
    if not isinstance(songs_root, str) or not songs_root.strip():
        raise ConfigError("songs_root 必须是非空路径")
    merged["songs_root"] = songs_root.strip()

    encoder = str(merged.get("encoder", "auto"))
    if encoder not in VALID_ENCODERS:
        raise ConfigError(f"不支持的编码器: {encoder}")
    merged["encoder"] = encoder

    recording = merged.get("recording")
    if not isinstance(recording, dict):
        raise ConfigError("recording 必须是对象")
    for key, lower, upper in (
        # 分辨率以像素计，fps 以帧/秒计；统一转成整数供录制命令使用。
        ("width", 640, 7680),
        ("height", 360, 4320),
        ("fps", 24, 120),
    ):
        try:
            value = int(recording[key])
        except (KeyError, TypeError, ValueError) as exc:
            raise ConfigError(f"recording.{key} 必须是整数") from exc
        if not lower <= value <= upper:
            raise ConfigError(f"recording.{key} 必须在 {lower} 到 {upper} 之间")
        recording[key] = value
    quality = str(recording.get("quality", "high"))
    if quality not in VALID_QUALITIES:
        raise ConfigError(f"不支持的画质档位: {quality}")
    recording["quality"] = quality

    web = merged.get("web")
    if not isinstance(web, dict):
        raise ConfigError("web 必须是对象")
    host = str(web.get("host", "127.0.0.1")).strip()
    # Web 服务能够访问本地歌曲文件，因此配置入口只接受回环地址。
    if host not in {"127.0.0.1", "localhost"}:
        raise ConfigError("本地 Web 应用只允许绑定 127.0.0.1 或 localhost")
    web["host"] = host
    try:
        port = int(web.get("port", 0))
    except (TypeError, ValueError) as exc:
        raise ConfigError("web.port 必须是整数") from exc
    if not 0 <= port <= 65535:
        raise ConfigError("web.port 必须在 0 到 65535 之间")
    web["port"] = port
    web["open_browser"] = bool(web.get("open_browser", True))
    merged["version"] = CONFIG_VERSION
    return merged


def load_config(path: str | Path | None = None) -> tuple[dict[str, Any], list[str]]:
    """返回 (有效配置, 警告列表)；首次启动没有文件属于正常情况，不产生警告。

    文件缺失不算错误：直接返回默认配置且无警告；文件存在但无法解析或
    校验失败时同样回退默认配置，但附上一条可展示的警告（不抛出异常，
    让 Web/CLI 都能带着降级配置继续启动）。
    """
    target = Path(path) if path else config_path()
    if not target.is_file():
        return deepcopy(DEFAULT_CONFIG), []
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        return validate_config(raw), []
    except (OSError, json.JSONDecodeError, ConfigError) as exc:
        return deepcopy(DEFAULT_CONFIG), [f"无法读取 {target.name}，已使用默认配置: {exc}"]


def save_config(data: dict[str, Any], path: str | Path | None = None) -> dict[str, Any]:
    """校验后以同目录临时文件替换配置，并返回实际保存的规范化结果。"""
    target = Path(path) if path else config_path()
    validated = validate_config(data)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(
            json.dumps(validated, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        # os.replace 在 Windows 上也是原子替换：要么旧文件完整、要么新文件
        # 完整，不会出现读到写了一半的配置，也无需先删旧文件再移动。
        os.replace(temporary, target)
    finally:
        # 清理失败（杀毒软件锁定、沙箱拦截删除等）不影响保存结果
        try:
            if temporary.exists():
                temporary.unlink()
        except OSError:
            pass
    return validated


def resolve_songs_root(config: dict[str, Any] | None = None) -> Path:
    """解析歌曲库绝对路径；相对路径不受当前终端工作目录影响。

    expanduser 先展开开头的 ~；相对路径一律拼到 PROJECT_ROOT 之下而不是
    进程当前目录，保证从任意位置调用（Web 服务、后台任务、脚本）得到
    同一结果。路径不存在时 resolve() 同样返回规范化结果，不做存在性检查。
    """
    active = config if config is not None else load_config()[0]
    path = Path(active["songs_root"]).expanduser()
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path.resolve()
