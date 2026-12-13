"""验证 mra.config 的配置读写约束与 mra.ffmpeg_capabilities 的编码器探测/回退/参数约定。

配置用例使用临时目录验证缺省值、原子保存与安全约束；编码器用例统一用 mock 替身
固定探测结果与进程返回值，避免本机 GPU / ffmpeg 环境的差异影响测试结果。"""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mra import ffmpeg_capabilities as ff
from mra.config import DEFAULT_CONFIG, ConfigError, load_config, save_config


class ConfigTests(unittest.TestCase):
    """覆盖 mra.config 的默认配置、保存后重读，以及不允许远程监听的配置约束。"""

    def test_missing_config_uses_defaults(self):
        """配置文件不存在时 load_config 返回默认配置（encoder=auto、fps=60）且无警告。"""
        with tempfile.TemporaryDirectory() as tmp:
            config, warnings = load_config(Path(tmp) / "missing.json")
        self.assertEqual(config["encoder"], "auto")
        self.assertEqual(config["recording"]["fps"], 60)
        self.assertEqual(warnings, [])

    def test_config_is_validated_and_saved_atomically(self):
        """save_config 后 load_config 重读应得到一致内容，验证校验与原子写入往返无损。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            data = {**DEFAULT_CONFIG, "encoder": "h264_nvenc"}
            saved = save_config(data, path)
            loaded, warnings = load_config(path)
        self.assertEqual(saved, loaded)
        self.assertEqual(loaded["encoder"], "h264_nvenc")
        self.assertEqual(warnings, [])

    def test_remote_web_binding_is_rejected(self):
        """host 设为 0.0.0.0（允许远程访问）时 save_config 必须抛出 ConfigError。"""
        data = {**DEFAULT_CONFIG, "web": {**DEFAULT_CONFIG["web"], "host": "0.0.0.0"}}
        with self.assertRaises(ConfigError):
            save_config(data, Path("unused.json"))


class EncoderTests(unittest.TestCase):
    """固定每个编码器的可用性和进程结果，检查自动选择、手动回退及运行失败后的 CPU 兜底。"""

    def tearDown(self):
        """清理进程级探测缓存，避免本用例注入的设备状态泄漏给下一个用例。"""
        # 探测结果是进程级缓存，清空后下一个测试才会使用自己的模拟设备状态。
        ff.clear_capability_cache()

    def test_auto_selection_prefers_nvenc_then_qsv(self):
        """preference=auto 时按 NVENC→QSV→AMF→libx264 的优先级取第一个可用项，并带回 ffmpeg 版本号。"""
        probes = {
            "h264_nvenc": ff.EncoderProbe("h264_nvenc", "NVIDIA NVENC", False, "no gpu"),
            "h264_qsv": ff.EncoderProbe("h264_qsv", "Intel Quick Sync", True),
            "h264_amf": ff.EncoderProbe("h264_amf", "AMD AMF", False, "no amf"),
            "libx264": ff.EncoderProbe("libx264", "CPU Software", True),
        }
        with mock.patch.object(ff, "_probe_encoder", side_effect=lambda _path, codec: probes[codec]), \
             mock.patch.object(ff, "_ffmpeg_version", return_value="7.1"):
            result = ff.detect_capabilities(
                ffmpeg="ffmpeg.exe", ffprobe="ffprobe.exe", preference="auto",
            )
        self.assertEqual(result.selected, "h264_qsv")
        self.assertEqual(result.version, "7.1")

    def test_unavailable_manual_preference_falls_back_to_first_available(self):
        """手动指定不可用的 h264_nvenc 时回退到探测结果中第一个可用编码器（h264_qsv）。"""
        def probe(_path, codec):
            return ff.EncoderProbe(
                codec, ff.ENCODER_NAMES[codec], codec in {"h264_qsv", "libx264"},
            )
        with mock.patch.object(ff, "_probe_encoder", side_effect=probe), \
             mock.patch.object(ff, "_ffmpeg_version", return_value="5.1"):
            result = ff.detect_capabilities(
                ffmpeg="ffmpeg.exe", preference="h264_nvenc",
            )
        self.assertEqual(result.selected, "h264_qsv")

    def test_failed_hardware_command_retries_with_cpu(self):
        """硬件编码命令实际执行失败时用 CPU 编码器重试一次，返回第二次进程结果与最终编码器。"""
        # 模拟探测可用但实际硬件编码失败的情况，第二次执行应切换为 libx264。
        capabilities = ff.FFmpegCapabilities(
            ffmpeg="ffmpeg.exe",
            ffprobe=None,
            version="7.1",
            encoders=(),
            selected="h264_nvenc",
        )
        failed = subprocess.CompletedProcess(
            ["ffmpeg", "h264_nvenc"], 1, "", "nvenc failed",
        )
        passed = subprocess.CompletedProcess(
            ["ffmpeg", "libx264"], 0, "", "",
        )
        with mock.patch.object(ff, "detect_capabilities", return_value=capabilities), \
             mock.patch.object(ff.subprocess, "run", side_effect=[failed, passed]) as run:
            result, codec = ff.run_with_fallback(
                lambda selected: ["ffmpeg", selected],
                ffmpeg="ffmpeg.exe",
            )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(codec, "libx264")
        self.assertEqual(run.call_count, 2)

    def test_encoder_arguments_keep_cpu_crf_and_hardware_quality(self):
        """按编码器生成对应质量参数：CPU 用 -crf、NVENC 用 -cq:v、QSV 用 -global_quality，勿互相混淆。"""
        self.assertIn("-crf", ff.encoder_args("libx264", "high"))
        self.assertIn("-cq:v", ff.encoder_args("h264_nvenc", "high"))
        self.assertIn("-global_quality", ff.encoder_args("h264_qsv", "high"))


if __name__ == "__main__":
    unittest.main()
