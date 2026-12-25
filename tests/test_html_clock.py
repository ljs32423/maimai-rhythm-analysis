"""执行生成页面的实际时钟代码，检验视频帧、缓冲和跳转之间的切换。"""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from mra.difficulty import offset_file_path
from mra.make_html import generate_html


class HtmlClockTests(unittest.TestCase):
    def page(self, offset):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "maidata.txt").write_text(
                "&title=Test\n&wholebpm=120\n&first=0.2\n&lv_5=13\n"
                "&inote_5=(120){4}1,2,(240)3,4,E\n", encoding="utf-8",
            )
            (root / "MASTER_strip.svg").write_text(
                '<svg width="640" height="60"></svg>', encoding="utf-8",
            )
            delay = offset_file_path(root, 5)
            delay.parent.mkdir(parents=True)
            delay.write_text(offset, encoding="utf-8")
            return Path(generate_html(root, "test", 5)).read_text(encoding="utf-8")

    def test_audio_clock_uses_chart_offset_without_preview_video(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "maidata.txt").write_text(
                "&title=Test <x>\n&wholebpm=120\n&first=0.23\n&lv_5=13\n"
                "&inote_5=(120){4}1,2,3,4,E\n", encoding="utf-8",
            )
            (root / "MASTER_strip.svg").write_text('<svg width="640" height="60"></svg>', encoding="utf-8")
            (root / "track.mp3").write_bytes(b"test")
            delay = offset_file_path(root, 5)
            delay.parent.mkdir(parents=True)
            delay.write_text("0.8", encoding="utf-8")
            page = Path(generate_html(root, "test", 5)).read_text(encoding="utf-8")
            self.assertIn('<audio id="pv"', page)
            self.assertIn("audio/mpeg", page)
            self.assertIn('Test &lt;x&gt;', page)
            self.assertIn("const VIDEO_OFFSET_SVG = 0.23;", page)
            (root / "bg.png").touch()
            updated = Path(generate_html(root, "test", 5)).read_text(encoding="utf-8")
            self.assertIn('class="jacket"', updated)

    def test_invalid_alignment_cannot_break_generated_javascript(self):
        self.assertIn("const VIDEO_OFFSET_SVG = 0.0;", self.page("nan"))

    @unittest.skipUnless(shutil.which("node"), "需要 Node.js 执行生成页面的脚本")
    def test_clock_after_rate_change_buffering_and_seek(self):
        active = self.page("0.25").rsplit("<script>", 1)[1].split("</script>", 1)[0]
        dom = """
const assert = require('node:assert/strict');
const element = () => ({
    style: {setProperty() {}}, dataset: {}, load() {},
    getBoundingClientRect() { return {left: 100, width: 40} },
    events: {}, addEventListener(name, fn) { this.events[name] = fn },
});
const window = {location: {}, innerWidth: 1280, innerHeight: 720, addEventListener() {}};
const media = Object.assign(element(), {
    currentSrc: 'pv', readyState: 4, duration: 60, currentTime: 0, paused: false,
});
const HTMLMediaElement = {HAVE_FUTURE_DATA: 3};
const document = {
    documentElement: element(), body: element(), addEventListener() {},
    getElementById: id => id === 'pv' ? media : element(), querySelector: element,
};
const requestAnimationFrame = () => 1;
"""
        checks = """
setDelaySvg(100);
assert.equal(videoStateSvg(1.85).beat, 4);
playingSvg = true;
pvSvg.playbackRate = 2;
compositorScrollSvg = true;
stripAnimationSvg = {currentTime: 0, pause() {}, play() {}};
// 这一帧将在 10 ms 后上屏，当前时刻应比它早 20 ms 的媒体时间。
observeVideoFrameSvg(1000, {mediaTime: 5, expectedDisplayTime: 1010});
assert.equal(playbackTimeSvg(1010), 5);
assert.equal(stripAnimationSvg.currentTime, 4980);
// 无视频帧回调时，音轨速度切换期间的解码延迟不能变成永久误差。
pvSvg.currentTime = 5.3;
frameSvg(1300);
assert.equal(playbackTimeSvg(1300), 5.3);
assert.equal(stripAnimationSvg.currentTime, 5300);
pvSvg.events.stalled();
assert.equal(videoBufferingSvg, false);
pvSvg.readyState = 2;
pvSvg.events.waiting();
assert.equal(videoBufferingSvg, true);
seekSvg(12.5);
assert.equal(playbackTimeSvg(), 12.5);
assert.equal(stripAnimationSvg.currentTime, 12500);
playingSvg = false;
pvSvg.paused = true;
pvSvg.events.stalled();
assert.equal(videoBufferingSvg, false);
"""
        result = subprocess.run(
            ["node", "-"], input=dom + active + checks,
            capture_output=True, encoding="utf-8", timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
