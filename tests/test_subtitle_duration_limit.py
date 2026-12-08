"""Regression: native subtitle metadata is not subject to the download cap."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bili_vision import on_demand, video_source


URL = "https://www.bilibili.com/video/BV1K412z3EYv"
KEY = "BV1K412z3EYv"


class SubtitleDurationLimitTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        for target, value in (
            ("CACHE_DIR", Path(directory.name)),
            ("MAX_VIDEO_SECONDS", 1200),
        ):
            patcher = patch.object(video_source, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.cache_stats = patch.object(video_source, "cache_stats", return_value={})
        self.cache_stats.start()
        self.addCleanup(self.cache_stats.stop)
        self.ydl = patch.object(video_source.yt_dlp, "YoutubeDL")
        self.mock_ydl = self.ydl.start()
        self.addCleanup(self.ydl.stop)
        self.extract = self.mock_ydl.return_value.__enter__.return_value.extract_info

    def set_duration(self, duration):
        self.extract.return_value = {
            "duration": duration, "webpage_url": URL, "title": "test video",
        }

    def test_long_metadata_cold_and_cached(self):
        for duration in (1200, 1201, 3600, 5276, 10800):
            with self.subTest(duration=duration):
                self.set_duration(duration)
                info = video_source.get_info(URL, refresh=True)
                self.assertEqual(info["duration_seconds"], duration)
                self.assertEqual(video_source.get_info(URL)["duration_seconds"], duration)
                self.extract.assert_called_with(URL, download=False)
        self.assertEqual(self.extract.call_count, 5)

    def test_over_limit_new_download_still_rejected(self):
        self.set_duration(5276)
        for warm_cache in (False, True):
            with self.subTest(warm_cache=warm_cache):
                if warm_cache:
                    video_source.get_info(URL)
                self.extract.reset_mock()
                with patch.object(video_source.limiter, "check_download") as quota:
                    with self.assertRaisesRegex(ValueError, "at most 1200s"):
                        video_source.ensure_video(URL)
                    quota.assert_not_called()
                for call in self.extract.call_args_list:
                    self.assertFalse(call.kwargs["download"])

    def test_long_video_native_subtitles_do_not_download_or_run_asr(self):
        self.set_duration(5276)
        state = {
            "status": "ok", "language": "zh-CN",
            "segments": [{"start": 5000.0, "end": 5060.0, "text": "native subtitle"}],
        }
        with (
            patch.object(on_demand, "_subtitle_state", return_value=(state, False)) as subtitles,
            patch.object(on_demand, "_extract_gap") as asr,
            patch.object(on_demand, "_log_request"),
            patch.object(video_source.limiter, "check_download") as quota,
        ):
            result = on_demand.get_transcript(URL, start=5000, end=5060)
        subtitles.assert_called_once_with(URL, KEY)
        self.assertEqual(result["source"], "bilibili_subtitle")
        self.assertTrue(result["complete"])
        self.assertEqual(result["full_text"], "native subtitle")
        self.assertEqual(result["timings"]["asr_audio_seconds"], 0)
        asr.assert_not_called()
        quota.assert_not_called()
        self.extract.assert_called_once_with(URL, download=False)


if __name__ == "__main__":
    unittest.main()
