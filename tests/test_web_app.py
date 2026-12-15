"""验证本地 Web API、资源缓存、编辑保存和服务停机，保留真实路由校验链。"""

import errno
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException
from fastapi.testclient import TestClient

from mra.difficulty import sweep_json_path, sweep_maidata_path
from mra.simai_parser import parse_maidata_content
from mra.sweep_marks import sweep_maidata_semantically_equal
from mra import web_app
from mra.web_app import (WEB_ROOT, _atomic_text, _safe_song, _song_catalog_summary,
                         create_app)


MAIDATA = """&title=Web Test
&artist=Tester
&wholebpm=150
&first=0
&lv_5=13+
&des_5=Chart Author
&inote_5=(150){4}1,2,3,E
"""

MULTI_MAIDATA = MAIDATA + """&lv_6=14+
&des_6=Another Author
&inote_6=(150){4}4,5,6,E
"""


class WebAppTests(unittest.TestCase):
    """每例使用隔离歌曲库和配置，通过 TestClient 调用应用而无需监听真实端口。"""

    def setUp(self):
        """创建最小 MASTER 歌曲和独立应用实例，防止测试读取或写入用户歌曲库。"""
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name) / "songs"
        self.song = self.root / "Web Test"
        self.song.mkdir(parents=True)
        (self.song / "maidata.txt").write_text(MAIDATA, encoding="utf-8")
        self.config_path = Path(self.temporary.name) / "config.json"
        self.app = create_app(config_file=self.config_path, songs_root=self.root)
        self.client = TestClient(self.app)

    def tearDown(self):
        """清理本例创建的配置与歌曲产物。"""
        self.temporary.cleanup()

    def test_health_and_song_library(self):
        """健康检查返回 ok；歌曲列表包含目录内歌曲，且其 MASTER 难度尚未有扫键标记产物。"""
        self.assertEqual(self.client.get("/api/health").json(), {"status": "ok"})
        response = self.client.get("/api/songs")
        self.assertEqual(response.status_code, 200)
        song = response.json()["songs"][0]
        self.assertEqual(song["title"], "Web Test")
        self.assertEqual(song["difficulties"][0]["id"], 5)
        self.assertFalse(song["difficulties"][0]["outputs"]["sweep"])

    def test_main_bounds_graceful_shutdown_wait(self):
        """web_app.main 解析 CLI 端口并覆盖配置，最终以 host/port 调用 _run_web_server。"""
        config = {
            "web": {
                "host": "127.0.0.1",
                "port": 0,
                "open_browser": False,
            },
        }
        instance_file = Path(self.temporary.name) / "instance.json"
        fake_app = object()
        with mock.patch.object(web_app, "load_config", return_value=(config, [])), \
             mock.patch.object(web_app, "resolve_songs_root", return_value=self.root), \
             mock.patch.object(web_app, "_cleanup_stale_videos"), \
             mock.patch.object(web_app, "_running_instance_url", return_value=None), \
             mock.patch.object(web_app, "create_app", return_value=fake_app), \
             mock.patch.object(web_app, "INSTANCE_FILE", instance_file), \
             mock.patch.object(web_app, "_run_web_server") as run:
            result = web_app.main(["--no-browser", "--port", "43123"])

        self.assertEqual(result, 0)
        run.assert_called_once_with(
            mock.ANY,
            fake_app,
            host="127.0.0.1",
            port=43123,
        )

    def test_server_signal_notifies_event_streams_before_shutdown(self):
        """停机信号到达时先置位 shutdown_requested 通知事件流，再按优雅关闭超时进入关闭流程。"""
        # 用假的 Uvicorn Server 记录调用顺序，确认先通知流退出，再进入服务器关闭流程。
        observed = []
        config_kwargs = {}
        app = SimpleNamespace(
            state=SimpleNamespace(shutdown_requested=threading.Event()),
        )

        class FakeServer:
            def __init__(self, *, config):
                self.config = config
                self.started = True

            def run(self):
                self.handle_exit(2, None)

            def handle_exit(self, _sig, _frame):
                observed.append(app.state.shutdown_requested.is_set())

        def fake_config(*args, **kwargs):
            config_kwargs.update(kwargs)
            return args[0]

        fake_uvicorn = SimpleNamespace(Server=FakeServer, Config=fake_config)
        web_app._run_web_server(
            fake_uvicorn,
            app,
            host="127.0.0.1",
            port=43123,
        )

        self.assertEqual(observed, [True])
        self.assertEqual(
            config_kwargs["timeout_graceful_shutdown"],
            web_app.GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS,
        )

    def test_catalog_reuses_index_until_explicit_refresh(self):
        """catalog=true 的目录响应在显式 refresh 前复用索引；刷新时才重新汇总，且目录项不携带 outputs 明细。"""
        with mock.patch(
            "mra.web_app._song_catalog_summary",
            wraps=_song_catalog_summary,
        ) as summarize:
            first = self.client.get("/api/songs?catalog=true")
            second = self.client.get("/api/songs?catalog=true")
            refreshed = self.client.get("/api/songs?catalog=true&refresh=true")

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.json(), first.json())
        self.assertEqual(refreshed.status_code, 200)
        self.assertEqual(summarize.call_count, 2)
        song = first.json()["songs"][0]
        self.assertNotIn("outputs", song["difficulties"][0])

    def test_catalog_distinguishes_identical_titles_by_chart_data(self):
        cases = {
            "标准目录": ("&shortid=146\n" + MAIDATA, "标准"),
            "同名的另一张标准谱": ("&shortid=383\n" + MAIDATA, "标准"),
            "无类型后缀": ("&shortid=10146\n" + MAIDATA, "DX"),
            "重名 [dx] [原目录]": (MAIDATA, "DX"),
            "触摸谱面": (MAIDATA.replace("1,2,3", "A1,2,3"), "DX"),
            "注释": (MAIDATA + "|| A1,1x,C\n", "标准"),
        }
        for name, (score, _) in cases.items():
            folder = self.root / name
            folder.mkdir()
            (folder / "maidata.txt").write_text(score, encoding="utf-8")
        for url in ("/api/songs?catalog=true", "/api/songs"):
            songs = self.client.get(url).json()["songs"]
            self.assertEqual({s["title"] for s in songs}, {"Web Test"})
            self.assertEqual({s["id"]: s["chart_type"] for s in songs},
                             {"Web Test": "标准", **{k: v[1] for k, v in cases.items()}})

    def test_catalog_cover_is_a_versioned_cached_thumbnail(self):
        """封面以带版本号 ?v= 的 webp 缩略图输出，并附带 immutable 缓存头。"""
        from PIL import Image

        cover = self.song / "bg.png"
        Image.new("RGB", (1200, 800), "#cc3366").save(cover)

        catalog = self.client.get(
            "/api/songs?catalog=true&refresh=true",
        ).json()["songs"][0]
        self.assertIn("?v=", catalog["cover_url"])

        response = self.client.get(catalog["cover_url"])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "image/webp")
        self.assertIn("immutable", response.headers["cache-control"])

    def test_generated_analysis_html_is_never_served_from_stale_cache(self):
        """动态生成的分析 HTML 使用 no-store 缓存策略，避免浏览器复用旧文件。"""
        analysis = self.song / "outputs" / "MASTER" / "html" / "analysis.html"
        analysis.parent.mkdir(parents=True)
        analysis.write_text("<html>fresh offset</html>", encoding="utf-8")

        response = self.client.get(
            "/library/Web%20Test/outputs/MASTER/html/analysis.html",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertIn("fresh offset", response.text)

    def test_generated_rhythm_svg_is_never_served_from_stale_cache(self):
        """动态生成的节奏 SVG 同样禁止缓存，保证修改后立即可见。"""
        strip = self.song / "outputs" / "MASTER" / "strip" / "strip.svg"
        strip.parent.mkdir(parents=True)
        strip.write_text("<svg></svg>", encoding="utf-8")

        response = self.client.get(
            "/library/Web%20Test/outputs/MASTER/strip/strip.svg",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")

    def test_library_uses_solid_black_background(self):
        css = (WEB_ROOT / "app.css").read_text(encoding="utf-8")
        body = css.split("body {", 1)[1].split("}", 1)[0]
        self.assertIn("--bg: #000;", css)
        self.assertIn("background: var(--bg);", body)
        self.assertNotIn("gradient(", body)

    def test_starting_job_saves_dirty_editors_before_submission(self):
        """前端 startJob 在提交任务前先保存小节与扫键编辑器（页面源码中的顺序断言）。"""
        script = (WEB_ROOT / "app.js").read_text(encoding="utf-8")
        start_job = script.split("async function startJob()", 1)[1].split(
            "function renderJob(job)", 1,
        )[0]

        self.assertLess(
            start_job.index("await saveMeter();"),
            start_job.index('await api("/api/jobs"'),
        )
        self.assertLess(
            start_job.index("await saveSweep();"),
            start_job.index('await api("/api/jobs"'),
        )

    def test_meter_can_be_saved_and_reloaded(self):
        """小节配置经 PUT 落盘后 GET 能原样读回，含 7/8 变化点。"""
        payload = {
            "data": {
                "default": "4/4",
                "sections": [
                    {"start_beat": 0, "signature": "4/4"},
                    {"start_beat": 16, "signature": "7/8"},
                ],
            },
        }
        response = self.client.put("/api/songs/Web%20Test/meter/5", json=payload)
        self.assertEqual(response.status_code, 200)
        loaded = self.client.get("/api/songs/Web%20Test/meter/5").json()
        self.assertTrue(loaded["exists"])
        self.assertEqual(loaded["data"]["sections"][1]["signature"], "7/8")

    def test_sweep_point_edits_are_isolated_and_detect_conflicts(self):
        url = "/api/songs/Web%20Test/sweep-points/5"
        data = self.client.get(url).json()
        self.assertEqual([point["beat"] for point in data["points"]], [0, 1, 2])
        self.assertEqual([point["keys"] for point in data["points"]], ["1", "2", "3"])
        self.assertFalse(sweep_json_path(self.song, 5).exists())
        data["edits"]["added"] = [0.5]
        self.assertEqual(self.client.put(url, json={"data": data}).status_code, 422)
        data["edits"]["added"] = [1]
        saved = self.client.put(url, json={"data": data})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()["markers"], 1)
        data["edits"]["added"] = [0]
        self.assertEqual(self.client.put(url, json={"data": data}).status_code, 409)
        self.assertEqual(self.client.get(url).json()["edits"]["added"], [1])
        self.assertFalse(sweep_maidata_path(self.song, 5).exists())
        self.assertEqual(self.client.get(url[:-1] + "6").status_code, 404)

    def test_sweep_file_is_validated_and_saved(self):
        """保存扫键文件前会用解析器校验内容，保存结果返回标记数且文件内容与回读一致。"""
        displayed = self.client.get("/api/songs/Web%20Test/sweep/5").json()["content"]
        marked = displayed.replace("1,2,3", "1/S,2,3")
        with mock.patch(
            "mra.web_app.parse_maidata_content",
            wraps=parse_maidata_content,
        ) as parse_content:
            response = self.client.put(
                "/api/songs/Web%20Test/sweep/5", json={"content": marked},
            )
        self.assertEqual(response.status_code, 200)
        parse_content.assert_any_call(marked)
        saved = response.json()
        self.assertEqual(saved["markers"], 1)
        self.assertEqual(saved["content"], marked)
        self.assertFalse(sweep_maidata_path(self.song, 5).exists())
        edits = json.loads(sweep_json_path(self.song, 5).read_text(encoding="utf-8"))
        self.assertEqual(edits["added"], [0])
        self.assertEqual(
            self.client.get("/api/songs/Web%20Test/sweep/5").json()["content"],
            marked,
        )

    def test_each_difficulty_uses_an_independent_sweep_file(self):
        """难度 5 与 6 的扫键内容互不包含对方难度；仅保存 5 时只生成难度 5 的文件，6 的原内容不受影响。"""
        (self.song / "maidata.txt").write_text(MULTI_MAIDATA, encoding="utf-8")

        master = self.client.get("/api/songs/Web%20Test/sweep/5").json()
        remaster = self.client.get("/api/songs/Web%20Test/sweep/6").json()

        self.assertEqual(master["difficulty"], 5)
        self.assertEqual(remaster["difficulty"], 6)
        self.assertEqual(master["source"], "maidata")
        self.assertEqual(remaster["source"], "maidata")
        self.assertIn("&inote_5=", master["content"])
        self.assertNotIn("&inote_6=", master["content"])
        self.assertIn("&inote_6=", remaster["content"])
        self.assertNotIn("&inote_5=", remaster["content"])

        marked = master["content"].replace("1,2,3", "1/S,2,3")
        saved = self.client.put(
            "/api/songs/Web%20Test/sweep/5", json={"content": marked},
        )

        self.assertEqual(saved.status_code, 200)
        self.assertTrue(sweep_json_path(self.song, 5).is_file())
        self.assertFalse(sweep_json_path(self.song, 6).exists())
        self.assertFalse(sweep_maidata_path(self.song, 6).exists())
        self.assertEqual(
            self.client.get("/api/songs/Web%20Test/sweep/6").json()["content"],
            remaster["content"],
        )

    def test_sweep_payload_must_match_route_difficulty(self):
        """内容混入其他难度返回 422；不存在的难度返回 404；缺少难度参数返回 400。"""
        (self.song / "maidata.txt").write_text(MULTI_MAIDATA, encoding="utf-8")

        wrong = self.client.put(
            "/api/songs/Web%20Test/sweep/5",
            json={"content": MULTI_MAIDATA},
        )

        self.assertEqual(wrong.status_code, 422)
        self.assertIn("只包含难度 5", wrong.json()["detail"])
        self.assertEqual(
            self.client.get("/api/songs/Web%20Test/sweep/7").status_code,
            404,
        )
        self.assertEqual(
            self.client.get("/api/songs/Web%20Test/sweep").status_code,
            400,
        )

    def test_root_level_sweep_file_is_ignored(self):
        """歌曲根的旧式 maidata_sweep.txt 被忽略：接口返回源谱内容、不改写旧文件，且歌曲不报存在扫键。"""
        (self.song / "maidata.txt").write_text(MULTI_MAIDATA, encoding="utf-8")
        root_content = MULTI_MAIDATA.replace(
            "1,2,3,E", "1/S,2,3,E",
        ).replace("4,5,6,E", "4/S,5,6,E")
        root_path = self.song / "maidata_sweep.txt"
        root_path.write_bytes(root_content.replace("\n", "\r\n").encode("utf-8"))
        preserved = root_path.read_bytes()

        master = self.client.get("/api/songs/Web%20Test/sweep/5").json()

        self.assertFalse(master["exists"])
        self.assertEqual(master["source"], "maidata")
        self.assertNotIn("/S", master["content"])
        self.assertNotIn("&inote_6=", master["content"])
        self.assertEqual(root_path.read_bytes(), preserved)
        remaster = self.client.get("/api/songs/Web%20Test/sweep/6").json()
        self.assertEqual(remaster["source"], "maidata")
        self.assertNotIn("/S", remaster["content"])

        song = self.client.get("/api/songs/Web%20Test").json()
        self.assertFalse(song["sweep_exists"])

    def test_sweep_editor_cannot_change_chart_structure(self):
        """改动音符序列等谱面结构的保存被拒绝（422），且不产生标记文件。"""
        changed = MAIDATA.replace("1,2,3,E", "1,2,4,E")
        response = self.client.put(
            "/api/songs/Web%20Test/sweep/5", json={"content": changed},
        )
        self.assertEqual(response.status_code, 422)
        self.assertFalse(sweep_maidata_path(self.song, 5).exists())

    def test_sweep_save_tolerates_temp_cleanup_failure(self):
        """清理临时文件失败（模拟杀软锁定）不使保存失败，最终内容仍正确落盘。"""
        # 杀毒软件锁定或沙箱拦截删除时，清理临时文件失败不应使保存失败
        displayed = self.client.get("/api/songs/Web%20Test/sweep/5").json()["content"]
        marked = displayed.replace("1,2,3", "1/S,2,3")
        real_unlink = Path.unlink

        def flaky_unlink(self, *args, **kwargs):
            if self.name.startswith(".sweep.json."):
                raise OSError("simulated temp-file lock")
            return real_unlink(self, *args, **kwargs)

        with mock.patch.object(Path, "unlink", flaky_unlink):
            response = self.client.put(
                "/api/songs/Web%20Test/sweep/5", json={"content": marked},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["markers"], 1)
        self.assertEqual(
            self.client.get("/api/songs/Web%20Test/sweep/5").json()["content"],
            marked,
        )

    def test_sweep_get_reflows_variable_meter_without_writing_source(self):
        """GET 按已保存的拍号对粗网格做自由秒重排展示，但源谱与标记文件均不被写入。"""
        coarse = MAIDATA.replace("(150){4}1,2,3,E", "(150){2}1,2,3,E")
        (self.song / "maidata.txt").write_text(coarse, encoding="utf-8")
        meter = {
            "data": {
                "default": "4/4",
                "sections": [
                    {"start_beat": 0, "signature": "4/4"},
                    {"start_beat": 5, "signature": "3/4"},
                ],
            },
        }
        self.assertEqual(
            self.client.put(
                "/api/songs/Web%20Test/meter/5", json=meter,
            ).status_code,
            200,
        )

        response = self.client.get("/api/songs/Web%20Test/sweep/5")

        self.assertEqual(response.status_code, 200)
        content = response.json()["content"]
        self.assertFalse(response.json()["exists"])
        self.assertFalse(sweep_maidata_path(self.song, 5).exists())
        self.assertIn('1,2,\n3{#0.4},\n{#0.4},\nE', content)
        self.assertTrue(sweep_maidata_semantically_equal(coarse, content))

        saved = self.client.put(
            "/api/songs/Web%20Test/sweep/5", json={"content": content},
        )
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()["content"], content)
        self.assertFalse(sweep_maidata_path(self.song, 5).exists())
        self.assertEqual(self.client.get("/api/songs/Web%20Test/sweep/5").json()["content"], content)

    def test_atomic_text_reports_real_error_when_cleanup_fails(self):
        """写入失败时，临时文件清理失败不能掩盖真正的 os.replace 错误。"""
        # 写入失败时，临时文件清理失败不能掩盖真正的错误
        def bad_replace(*args, **kwargs):
            raise OSError("simulated replace failure")

        def bad_unlink(self, *args, **kwargs):
            raise OSError("simulated cleanup failure")

        with mock.patch("mra.web_app.os.replace", bad_replace), \
             mock.patch.object(Path, "unlink", bad_unlink):
            with self.assertRaises(OSError) as context:
                _atomic_text(self.root / "dummy.txt", "x")
        self.assertIn("replace failure", str(context.exception))

    def test_atomic_text_retries_transient_replace_lock(self):
        """对瞬时文件占用自动重试，第三次成功后写入内容。"""
        target = self.root / "retry.txt"
        real_replace = os.replace
        attempts = 0

        def flaky_replace(source, destination):
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise PermissionError(errno.EACCES, "simulated file lock")
            return real_replace(source, destination)

        with mock.patch("mra.web_app.os.replace", flaky_replace):
            _atomic_text(target, "saved", backup=False)

        self.assertEqual(attempts, 3)
        self.assertEqual(target.read_text(encoding="utf-8"), "saved")

    def test_atomic_text_does_not_reuse_legacy_pid_temp_file(self):
        """写入不使用旧进程遗留的 pid 临时文件，遗留文件保持原样。"""
        target = self.root / "fresh.txt"
        legacy_temp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        legacy_temp.write_text("orphaned", encoding="utf-8")

        _atomic_text(target, "saved", backup=False)

        self.assertEqual(target.read_text(encoding="utf-8"), "saved")
        self.assertEqual(legacy_temp.read_text(encoding="utf-8"), "orphaned")

    def test_sweep_write_error_returns_actionable_status(self):
        """写入被占用时返回 503 与请稍后重试的提示，不留下半成品文件。"""
        marked = MAIDATA.replace("1,2,3,E", "1/S,2,3,E")
        with mock.patch(
            "mra.web_app._atomic_text",
            side_effect=PermissionError(errno.EACCES, "simulated file lock"),
        ):
            response = self.client.put(
                "/api/songs/Web%20Test/sweep/5", json={"content": marked},
            )

        self.assertEqual(response.status_code, 503)
        self.assertIn("请稍后重试", response.json()["detail"])
        self.assertFalse(sweep_maidata_path(self.song, 5).exists())

    def test_invalid_meter_is_rejected_without_overwriting(self):
        """非法拍号（4/3）的小节保存被 422 拒绝，且不写入 meter.json。"""
        response = self.client.put(
            "/api/songs/Web%20Test/meter/5",
            json={"data": {"default": "4/3", "sections": []}},
        )
        self.assertEqual(response.status_code, 422)
        self.assertFalse((self.song / "outputs" / "MASTER" / "meter" / "meter.json").exists())

    def test_song_resolution_rejects_parent_traversal(self):
        """越界歌曲路径（父目录穿越）必须被 _safe_song 以 HTTPException 拒绝。"""
        with self.assertRaises(HTTPException):
            _safe_song(self.root, "..")

    def test_settings_are_persisted(self):
        """设置经 PUT 保存后写入配置文件，重读得到同样的 encoder。"""
        current = self.client.get("/api/settings").json()
        current["encoder"] = "libx264"
        response = self.client.put("/api/settings", json={"data": current})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            json.loads(self.config_path.read_text(encoding="utf-8"))["encoder"],
            "libx264",
        )

    def test_job_request_uses_validated_song_path(self):
        """提交任务前把 song_id 解析为校验过的绝对路径，再传给任务管理器。"""
        fake_job = mock.Mock()
        fake_job.to_dict.return_value = {"id": "job"}
        with mock.patch.object(self.app.state.jobs, "submit", return_value=fake_job) as submit:
            response = self.client.post(
                "/api/jobs",
                json={"song_id": "Web Test", "difficulty": 5, "force": True},
            )
        self.assertEqual(response.json(), {"id": "job"})
        submit.assert_called_once_with(self.song.resolve(), 5, True)


if __name__ == "__main__":
    unittest.main()
