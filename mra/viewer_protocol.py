"""桌面预览与 MajdataViewX 之间的连接、歌曲信息和播放参数。"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
from pathlib import Path
import re
import socket
import struct
import time

from .simai_parser import parse_hold_duration

MAJDATA_X_WS_HOST = "127.0.0.1"
MAJDATA_X_WS_PORT = 8083
MAJDATA_X_WS_PATH = "/majdata"
# 播放时的视图默认参数（与 Majdata 编辑器风格一致）：tap/touch 下落速度、
# 背景压暗系数 0.5 用于突出判定区；两代接口共用同一组数值。
DEFAULT_TAP_SPEED = 7.5
DEFAULT_TOUCH_SPEED = 7.5
DEFAULT_BACKGROUND_COVER = 0.5
MAJDATA_X_VOLUME = {
    "Answer": 0.8, "Break": 0.7, "Slide": 0.3, "Tap": 0.45, "Touch": 0.7, "Track": 0.9,
}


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
        self._send_frame(0x1, text.encode("utf-8"))

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        # 帧首字节 = FIN(0x80) | opcode；客户端帧必须置掩码位
        # 0x80，负载超过 125/65535 字节时改用 16/64 位扩展长度字段。
        header = bytearray([0x80 | opcode])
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
                # 客户端 Pong 也必须加掩码并原样回送 Ping 的数据。
                if opcode == 0x1:
                    return payload.decode("utf-8", errors="replace")
                if opcode == 0x8:
                    raise RuntimeError("MajdataViewX WebSocket 已关闭")
                if opcode == 0x9:
                    self._send_frame(0xA, payload)
        finally:
            self.sock.settimeout(old_timeout)

    def close(self) -> None:
        """尝试发出关闭帧后释放 socket，已断开的连接忽略发送错误。"""
        try:
            self._send_frame(0x8, b"")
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


def read_maidata_line(content: str, name: str, default: str = "") -> str:
    """读取 &name= 后的单行元数据，缺失时使用 default。"""
    match = re.search(rf"&{re.escape(name)}=([^\n\r]*)", content)
    return match.group(1).strip() if match else default


def read_maidata_field(content: str, name: str, default: str = "") -> str:
    """读取可跨行的 maidata 字段，到下一行的 & 字段或文件结尾为止。"""
    match = re.search(rf"&{re.escape(name)}=(.+?)(?:\r?\n&|$)", content, re.DOTALL)
    return match.group(1).strip() if match else default


def find_artwork(work_dir: Path) -> Path | None:
    """从临时素材中按 Cover、bg 及约定扩展名顺序选择封面。"""
    for stem in ("Cover", "bg"):
        for extension in (".png", ".jpg", ".jpeg"):
            path = work_dir / f"{stem}{extension}"
            if path.exists():
                return path
    return None


def _majdatax_slide_waits(fumen: str, bpm: float) -> str:
    """MajSimai 2.0.9 会丢弃 [2:1##8:1] 这类滑条。仅把等待段换成秒。"""
    def convert(match: re.Match) -> str:
        nonlocal bpm
        if match["tempo"]:
            bpm = float(match["tempo"])
        elif match["wait"]:
            seconds = parse_hold_duration(match["wait"], bpm)
            if seconds > 0 and math.isfinite(seconds):
                return f"[{seconds:.12f}##"
        return match[0]

    # 顺序跟踪变速，略过行尾注释里的伪 BPM 和谱面示例。移动段保持原样。
    return re.sub(
        r"\|\|[^\n]*|\(\s*(?P<tempo>\d+(?:\.\d+)?)\s*\)"
        r"|\[(?P<wait>(?:\d+(?:\.\d+)?#)?\d+:\d+)##",
        convert, fumen,
    )


def playback_payload(song_dir: Path, difficulty: int, work_dir: Path,
                            pv_path: Path | None) -> tuple[dict, dict, dict]:
    """构造新版接口的 (设置, 素材加载, 播放) 三份请求数据。

    maidata 的 &first 作为秒级 Offset 原样传递，仅适配滑条的分数等待写法。
    项目难度编号从 1 开始，传给 MajdataViewX 时转换为从 0 开始的编号。
    """
    content = (song_dir / "maidata.txt").read_text(encoding="utf-8")
    track = song_dir / "track.mp3"
    if not track.exists():
        raise FileNotFoundError(f"缺少音频: {track}")

    image_path = find_artwork(work_dir)
    fumen = read_maidata_field(content, f"inote_{difficulty}")
    if not fumen:
        raise ValueError(f"maidata.txt 中缺少 &inote_{difficulty}")
    if "##" in fumen:
        fumen = _majdatax_slide_waits(fumen, float(read_maidata_line(content, "wholebpm") or 120))

    first = float(read_maidata_line(content, "first", "0") or 0)
    level = read_maidata_line(content, f"lv_{difficulty}", "0") or "0"
    designer = read_maidata_line(content, f"des_{difficulty}", "") or ""
    # 三份请求体分别对应控制协议的 设置 / 素材加载 / 播放 三类消息：
    # setting 携带视图与音量设置，load 声明音轨/封面/PV 素材，play 携带整份
    # 谱面文本与播放参数。新版接口不再经桥接器转 JSON，谱面以多行文本下发。
    setting = {
        "ViewSetting": {
            "TapSpeed": DEFAULT_TAP_SPEED,
            "TouchSpeed": DEFAULT_TOUCH_SPEED,
            "SmoothSlideAnime": False,
            "BackgroundDim": DEFAULT_BACKGROUND_COVER,
            "ComboStatusType": 0,
            "JudgeDisplayMode": 0,
            "AutoMode": 0,
            "OutputFps": 60,
            "ResizeBg": False,
            "UIType": 0,
            "GlobalAudioOffset": 0,
            "LegacySlideLayer": False,
        },
        "VolumeSetting": dict(MAJDATA_X_VOLUME),
    }
    # 素材加载体：封面缺失时给空串、PV 未启用或转码失败时为 None，播放器按
    # 空值降级回默认背景。
    load = {
        "TrackPath": str(track),
        "ImagePath": str(image_path) if image_path else "",
        "VideoPath": str(pv_path) if pv_path else None,
    }
    # 播放体：难度编号由项目内 1 基转为 0 基传给播放
    # 端；Offset 原样透传谱面 &first 秒数；MaidataPath 指向含封面等素材的临时目录。
    play = {
        "Mode": 0,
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
