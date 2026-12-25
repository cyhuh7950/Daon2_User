"""동영상 개요(WO-F7V): 장면 검증·슬라이드 그리기·타임라인·자막·챕터·ffmpeg 합성·생성기."""
from __future__ import annotations

import io
import subprocess
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from daon2_user_api import studio_video as video
from daon2_user_api.studio_video_frames import Frame
from daon2_user_api.studio_context_builder import build_pack
from daon2_user_api.studio_validation import validate_video_scenes
from daon2_user_api.studio_workspace import StudioError
from daon2_user_api.tts_engines import AudioResult, TtsError, load_config
from test_studio_v2_generation import TEXT_A, TEXT_B, FakeReader, ScriptedLLM, gen_ctx, source
from test_tts_audio import FakeClient, StubGate, config_file

HAS_FFMPEG = video.ffmpeg_path() is not None

SCENES = {"title": "보험금 이야기", "scenes": [
    {"layout": "title", "title": "보험금 지급 안내", "bullets": [], "narration": "안녕하세요. 보험금 지급 안내를 시작합니다.", "refs": []},
    {"layout": "bullets", "title": "지급 기한", "bullets": ["접수일부터 3일 이내", "한도 1,000,000원"],
     "narration": "보험금은 청구서류를 접수한 날부터 3일 이내에 지급합니다. 한도는 사고당 1,000,000원입니다.",
     "speech": "보험금은 청구서류를 접수한 날부터 삼 일 이내에 지급합니다. 한도는 사고당 백만 원입니다.", "refs": ["S1"]},
    {"layout": "two_column", "title": "면책 기간", "bullets": ["계약일부터 90일", "즉시 통지"], "narration": "면책 기간은 계약일부터 90일입니다.", "refs": ["S2"]},
    {"layout": "table", "title": "요약", "bullets": [], "table": {"columns": ["항목", "내용"], "rows": [["기한", "3일"], ["면책", "90일"]]},
     "narration": "정리하면 기한은 3일, 면책은 90일입니다.", "refs": ["S1", "S2"]}]}


def _item(title, text):
    return {"title": title, "text": text, "value": None}


def _plan_scene(visual, headline, items, narration, refs, **extra):
    return {"visual": visual, "headline": headline, "items": items, "table": None, "chart": None, "notes": "", "refs": refs,
            "narration": narration, **extra}


# 동영상 v2 장면 계획(슬라이드 계획 형식 + 내레이션). 생성기 LLM 응답으로 쓴다.
PLAN = {"title": "보험금 이야기", "slides": [
    _plan_scene("cover", "보험금 지급 안내", [], "안녕하세요. 보험금 지급 안내를 시작합니다.", ["S1"]),
    _plan_scene("cards", "지급 기한", [_item("기한", "접수일부터 3일 이내"), _item("한도", "한도 1,000,000원")],
                "보험금은 청구서류를 접수한 날부터 3일 이내에 지급합니다. 한도는 사고당 1,000,000원입니다.", ["S1"],
                speech="보험금은 청구서류를 접수한 날부터 삼 일 이내에 지급합니다. 한도는 사고당 백만 원입니다."),
    _plan_scene("cards", "면책 기간", [_item("기간", "계약일부터 90일"), _item("통지", "즉시 통지")], "면책 기간은 계약일부터 90일입니다.", ["S2"]),
    _plan_scene("text", "요약", [_item("", "기한은 3일, 면책은 90일")], "정리하면 기한은 3일, 면책은 90일입니다.", ["S1", "S2"])]}


def pack():
    return build_pack((source(),), budget_chars=10_000)


class SentenceTests(unittest.TestCase):
    def test_split_on_punctuation_and_limit(self):
        self.assertEqual(video.split_sentences("첫 문장입니다. 둘째 문장입니까? 셋째!"), ["첫 문장입니다.", "둘째 문장입니까?", "셋째!"])
        long = " ".join(["단어"] * 150)
        parts = video.split_sentences(long, limit=50)
        self.assertTrue(all(len(p) <= 50 for p in parts))
        self.assertEqual(" ".join(parts), long)
        self.assertEqual(video.split_sentences("   "), [])


class ValidationTests(unittest.TestCase):
    def test_valid_scenes_keep_narration_and_speech(self):
        body, warnings, used = validate_video_scenes(SCENES, pack())
        self.assertEqual([s["layout"] for s in body["scenes"]], ["title", "bullets", "two_column", "table"])
        self.assertNotIn("notes", body["scenes"][0])
        self.assertIn("speech", body["scenes"][1])
        self.assertNotIn("speech", body["scenes"][0])
        self.assertIn("S1", used)

    def test_fallback_narration_and_minimum_scenes_and_anchor_check(self):
        data = {"title": "t", "scenes": [{**SCENES["scenes"][0]}, {**SCENES["scenes"][1], "narration": ""}, {**SCENES["scenes"][2], "narration": "지급은 77일이다."}]}
        body, warnings, _ = validate_video_scenes(data, pack())
        codes = [w["code"] for w in warnings]
        self.assertIn("NARRATION_FALLBACK", codes)
        self.assertIn("ANCHOR_MISMATCH", codes)
        self.assertTrue(body["scenes"][1]["narration"].startswith("지급 기한"))
        with self.assertRaises(StudioError):
            validate_video_scenes({"title": "t", "scenes": SCENES["scenes"][:2]}, pack())
        with self.assertRaises(StudioError):
            validate_video_scenes({"title": "t", "scenes": [{**s, "refs": ["S9"]} for s in SCENES["scenes"]]}, pack())


class RenderTests(unittest.TestCase):
    def test_every_layout_is_1280x720_and_flags_overflow(self):
        for index, scene in enumerate(SCENES["scenes"]):
            png, over = video.render_scene_png(scene, index + 1, 4)
            self.assertEqual(Image.open(io.BytesIO(png)).size, (1280, 720))
            self.assertEqual(over, [])
        crowded = {"layout": "bullets", "title": "가" * 90, "bullets": ["나" * 200] * 6, "refs": []}
        png, over = video.render_scene_png(crowded, 1, 1)
        self.assertIn("title", over)
        self.assertTrue(any(p.startswith("bullets") for p in over))
        self.assertEqual(Image.open(io.BytesIO(png)).size, (1280, 720))


class TimelineTests(unittest.TestCase):
    def audio(self, seconds, sentences):
        rate = 22050
        n = int(rate * seconds)
        step = n // sentences
        segs = tuple((round(i * step * 1000 / rate), round((i + 1) * step * 1000 / rate)) for i in range(sentences))
        return AudioResult(b"", round(seconds * 1000), segs, b"\x01\x00" * n, rate)

    def test_timeline_gaps_spans_and_cues(self):
        a, b = self.audio(1.0, 2), self.audio(2.0, 1)
        pcm, spans, cues = video.assemble_timeline([a, b], 22050)
        self.assertEqual(spans[0], {"start_ms": 0, "end_ms": 1450})        # 1.0초 + 장면 사이 450ms
        self.assertEqual(spans[1], {"start_ms": 1450, "end_ms": 4050})     # 2.0초 + 끝 600ms
        self.assertEqual(len(pcm) // 2, 22050 * 3 + 22050 * 450 // 1000 + 22050 * 600 // 1000)
        self.assertEqual(cues[1][0][0], 1450)
        shown = video.build_cues("첫째입니다. 둘째입니다.", None, cues[0], spans[0])
        self.assertEqual([c["text"] for c in shown], ["첫째입니다.", "둘째입니다."])
        merged = video.build_cues("하나. 둘. 셋.", None, cues[0], spans[0])        # 문장 수가 다르면 장면 전체 한 줄
        self.assertEqual(len(merged), 1)
        self.assertEqual((merged[0]["start_ms"], merged[0]["end_ms"]), (0, 1450))

    def test_vtt_and_chapter_metadata(self):
        body = {"scenes": [{"cues": [{"start_ms": 0, "end_ms": 1500, "text": "안녕 & <b> --> 끝"}]}, {"cues": [{"start_ms": 3_661_005, "end_ms": 3_662_000, "text": "둘"}]}]}
        vtt = video.render_vtt(body).decode("utf-8")
        self.assertTrue(vtt.startswith("WEBVTT\n"))
        self.assertIn("00:00:00.000 --> 00:00:01.500", vtt)
        self.assertIn("01:01:01.005 --> 01:01:02.000", vtt)
        self.assertIn("안녕 &amp; &lt;b> → 끝", vtt)
        meta = video.chapter_metadata([{"title": "a=b;c#d\\e", "start_ms": 0, "end_ms": 1000}])
        self.assertIn("title=a\\=b\\;c\\#d\\\\e", meta)
        self.assertIn("START=0", meta)
        self.assertTrue(meta.startswith(";FFMETADATA1"))


def _png(color):
    out = io.BytesIO()
    Image.new("RGB", (1280, 720), color).save(out, "PNG")
    return out.getvalue()


class _CaptureRunner:
    """가짜 ffmpeg: 받은 명령과 concat 목록을 남기고 명령의 마지막 인자(출력 파일)를 만든다. fail_first면 첫 호출은 시간 초과."""
    def __init__(self, fail_first=False):
        self.commands, self.listings, self.fail_first = [], [], fail_first

    def __call__(self, command, cwd=None, **kwargs):
        self.commands.append(list(command))
        listing = Path(cwd) / "list.txt"
        self.listings.append(listing.read_text(encoding="utf-8") if listing.is_file() else "")
        if self.fail_first and len(self.commands) == 1:
            raise subprocess.TimeoutExpired("ffmpeg", 1)
        (Path(cwd) / command[-1]).write_bytes(b"\x00\x00\x00\x18ftypmp42")

        class Done:
            returncode = 0
        return Done()

    def joined(self):
        return [" ".join(c) for c in self.commands]


class ComposeGraphTests(unittest.TestCase):
    FRAMES = [Frame(b"a", 0, 1000, "cut"), Frame(b"b", 1000, 2000, "scene"), Frame(b"c", 2000, 3000, "item")]

    def test_compose_builds_xfade_graph_for_transitions(self):
        runner = _CaptureRunner()
        video.compose_mp4(self.FRAMES, b"", [], ffmpeg="ffmpeg", runner=runner)
        commands = runner.joined()
        self.assertEqual(video.FPS, 24)
        self.assertEqual(len(commands), 4)   # 조각 3개 + 이어 붙이기
        seg0, seg1, seg2, final = commands
        self.assertEqual(" ".join(commands).count("xfade"), 2)
        self.assertIn("fps=24", seg0)
        # 조각 안에서 offset = 앞 구간 끝 - 전환(조각 시작 기준)
        self.assertIn("xfade=transition=fade:duration=0.400:offset=0.600", seg0)
        self.assertIn("xfade=transition=fade:duration=0.250:offset=0.750", seg1)
        self.assertNotIn("xfade", seg2)
        # 입력은 -loop 1 -framerate 24 -t <구간 길이>, 다음 그림은 전환 길이만큼만
        self.assertIn("-loop 1 -framerate 24 -t 1.000 -i f0.png -loop 1 -framerate 24 -t 0.400 -i f1.png", seg0)
        self.assertIn("-t 1.000 -i f1.png -loop 1 -framerate 24 -t 0.250 -i f2.png", seg1)
        for seg in (seg0, seg1, seg2):
            for keep in ("-frames:v 24", "-threads 2", "-preset veryfast", "-crf 30"):
                self.assertIn(keep, seg)
        self.assertIn("-f concat", final)
        self.assertIn("-c:v copy", final)
        for keep in ("-shortest", "-map_chapters 2", "-map 1:a"):
            self.assertIn(keep, final)
        self.assertEqual(runner.listings[-1], "file 'seg0.mp4'\nfile 'seg1.mp4'\nfile 'seg2.mp4'\n")

    def test_short_frames_merge_and_fades_clamp(self):
        frames = [Frame(b"a", 0, 1000, "cut"), Frame(b"b", 1000, 1020, "item"),   # 한 영상 프레임보다 짧다 → 앞 구간에 합친다
                  Frame(b"c", 1020, 1200, "scene"), Frame(b"d", 1200, 2000, "item")]
        runner = _CaptureRunner()
        video.compose_mp4(frames, b"", [], ffmpeg="ffmpeg", runner=runner)
        seg0, seg1, seg2, final = runner.joined()
        # 경계 프레임 round(1020*24/1000)=24, round(1200*24/1000)=29, 48 → 24·5·19 프레임
        self.assertIn("-frames:v 24", seg0)
        self.assertIn("-frames:v 5", seg1)
        self.assertIn("-frames:v 19", seg2)
        self.assertIn("duration=0.180:offset=0.820", seg0)   # min(0.4, 다음 구간 0.18)
        self.assertIn("duration=0.180:offset=0.028", seg1)   # min(0.25, 앞 구간 0.18), 5프레임(0.208) - 0.18
        self.assertIn("-i f0.png -loop 1 -framerate 24 -t 0.180 -i f1.png", seg0)   # 합친 뒤 번호: f1은 c

    def test_cut_inside_transition_chain_has_no_fade(self):
        frames = [Frame(b"a", 0, 1000, "cut"), Frame(b"b", 1000, 2000, "scene"), Frame(b"c", 2000, 3000, "cut")]
        runner = _CaptureRunner()
        video.compose_mp4(frames, b"", [], ffmpeg="ffmpeg", runner=runner)
        commands = runner.joined()
        self.assertEqual(" ".join(commands).count("xfade"), 1)
        self.assertNotIn("xfade", commands[1])

    def test_compose_uses_concat_when_transitions_off(self):
        for frames, transitions in ((self.FRAMES, False), ([Frame(b"a", 0, 500, "cut"), Frame(b"b", 500, 900, "cut")], True)):
            runner = _CaptureRunner()
            video.compose_mp4(frames, b"", [], ffmpeg="ffmpeg", runner=runner, transitions=transitions)
            self.assertEqual(len(runner.commands), 1)
            command = runner.joined()[0]
            self.assertIn("-f concat", command)
            self.assertNotIn("xfade", command)
            self.assertIn("-vf fps=24,format=yuv420p", command)
            self.assertIn(f"duration {(frames[0].end_ms / 1000):.3f}", runner.listings[0])

    def test_compose_retries_without_transitions_on_timeout(self):
        runner = _CaptureRunner(fail_first=True)
        mp4 = video.compose_mp4(self.FRAMES, b"", [], ffmpeg="ffmpeg", runner=runner)
        self.assertEqual(mp4[4:8], b"ftyp")
        first, second = runner.joined()
        self.assertIn("xfade", first)
        self.assertIn("-f concat", second)
        self.assertNotIn("xfade", second)
        self.assertIn("file 'f0.png'", runner.listings[1])

    def test_compose_retries_without_transitions_on_encode_failure(self):
        runner = _CaptureRunner()

        def failing_first(command, cwd=None, **kwargs):
            done = runner(command, cwd=cwd, **kwargs)
            if len(runner.commands) == 1:
                class Failed:
                    returncode = 1
                return Failed()
            return done
        mp4 = video.compose_mp4(self.FRAMES, b"", [], ffmpeg="ffmpeg", runner=failing_first)
        self.assertEqual(mp4[4:8], b"ftyp")
        first, second = runner.joined()
        self.assertIn("xfade", first)
        self.assertIn("-f concat", second)
        self.assertNotIn("xfade", second)

    def test_retry_timeout_again_fails(self):
        def timeout(*a, **k):
            raise subprocess.TimeoutExpired("ffmpeg", 1)
        with self.assertRaises(StudioError) as caught:
            video.compose_mp4(self.FRAMES, b"", [], ffmpeg="ffmpeg", runner=timeout)
        self.assertEqual((caught.exception.code, caught.exception.status), ("VIDEO_ENCODE_FAILED", 502))

    def test_segment_failure_is_encode_failed(self):
        class Done:
            returncode = 1
        with self.assertRaises(StudioError) as caught:
            video.compose_mp4(self.FRAMES, b"", [], ffmpeg="ffmpeg", runner=lambda *a, **k: Done())
        self.assertEqual(caught.exception.code, "VIDEO_ENCODE_FAILED")

    def test_tick_runs_between_segment_runs_and_can_cancel(self):
        events = []
        runner = _CaptureRunner()

        def recording(command, cwd=None, **kwargs):
            events.append("ffmpeg")
            return runner(command, cwd=cwd, **kwargs)
        video.compose_mp4(self.FRAMES, b"", [], ffmpeg="ffmpeg", runner=recording, tick=lambda: events.append("tick"))
        self.assertEqual(events, ["ffmpeg", "tick", "ffmpeg", "tick", "ffmpeg", "tick", "ffmpeg"])   # 조각 3개 사이사이, 이어 붙이기 전

        class Stop(Exception):
            pass

        def stop():
            raise Stop()
        with self.assertRaises(Stop):
            video.compose_mp4(self.FRAMES, b"", [], ffmpeg="ffmpeg", runner=_CaptureRunner(), tick=stop)

    def test_estimate_and_budget_cover_server_measurement(self):
        # 2026-12-10 ysna(aarch64) 작업자 컨테이너 실측: 14장면 7분(420초), 전환 구간 112개 합성 249.8초
        measured_s, duration_s, segments = 249.8, 420, 112
        estimate = video.estimate_compose_seconds(duration_s, segments, crossfade=True)
        self.assertGreaterEqual(estimate, measured_s * 1.2)   # 추정이 실측보다 낙관적이지 않다(여유 20% 이상)
        self.assertLessEqual(estimate, video.compose_budget(duration_s))   # 이 길이는 전환 경로를 고른다
        self.assertGreaterEqual(video.compose_budget(duration_s), measured_s * 1.3)   # 한도는 실측보다 30% 이상 크다

    def test_compose_budget_scales_with_length(self):
        self.assertEqual(video.compose_budget(60), video.FFMPEG_TIMEOUT)
        self.assertEqual(video.compose_budget(2400), round(2400 * video.BUDGET_PER_VIDEO_SECOND))
        self.assertGreater(video.compose_budget(2400), video.FFMPEG_TIMEOUT)
        timeouts = []
        runner = _CaptureRunner()

        def recording(command, cwd=None, timeout=None, **kwargs):
            timeouts.append(timeout)
            return runner(command, cwd=cwd, **kwargs)
        long = [Frame(b"a", 0, 1_200_000, "cut"), Frame(b"b", 1_200_000, 2_400_000, "cut")]
        video.compose_mp4(long, b"", [], ffmpeg="ffmpeg", runner=recording)
        self.assertGreater(timeouts[0], video.FFMPEG_TIMEOUT)
        self.assertLessEqual(timeouts[0], video.compose_budget(2400))

    def test_dense_long_video_skips_transitions_upfront_with_warning(self):
        frames = [Frame(b"a", i * 1500, (i + 1) * 1500, "cut" if i == 0 else "item") for i in range(1600)]   # 40분, 1.5초마다
        runner, warnings = _CaptureRunner(), []
        video.compose_mp4(frames, b"", [], ffmpeg="ffmpeg", runner=runner, warnings=warnings)
        self.assertEqual(len(runner.commands), 1)
        self.assertNotIn("xfade", runner.joined()[0])
        self.assertEqual(warnings, [{"code": "VIDEO_TRANSITIONS_SKIPPED", "path": "video"}])

    def test_long_video_lowers_audio_bitrate_to_fit_asset_limit(self):
        short_runner = _CaptureRunner()
        video.compose_mp4(self.FRAMES, b"", [], ffmpeg="ffmpeg", runner=short_runner)
        self.assertIn("-b:a 64k", short_runner.joined()[-1])
        frames = [Frame(b"a", i * 4000, (i + 1) * 4000, "cut" if i == 0 else "item") for i in range(600)]   # 40분, 4초마다
        runner, warnings = _CaptureRunner(), []
        video.compose_mp4(frames, b"", [], ffmpeg="ffmpeg", runner=runner, warnings=warnings)
        final = runner.joined()[-1]
        self.assertIn("xfade", " ".join(runner.joined()))
        self.assertNotIn("-b:a 64k", final)
        estimate = video.estimate_mp4_bytes(40 * 60, 600, crossfade=True, audio_kbps=int(final.split("-b:a ")[1].split("k")[0]))
        self.assertLessEqual(estimate, video.SIZE_TARGET_BYTES)
        self.assertEqual(warnings, [])

    def test_oversized_result_is_reencoded_compact_without_transitions(self):
        runner, warnings = _CaptureRunner(), []
        video.compose_mp4(self.FRAMES, b"", [], ffmpeg="ffmpeg", runner=runner, warnings=warnings, max_bytes=11)   # 가짜 결과는 12바이트
        commands = runner.joined()
        self.assertIn("xfade", " ".join(commands[:3]))
        self.assertNotIn("xfade", commands[-1])
        self.assertIn(f"-b:a {video.AUDIO_KBPS[-1]}k", commands[-1])
        self.assertEqual(warnings, [{"code": "VIDEO_TRANSITIONS_SKIPPED", "path": "video"}])

    def test_transition_fallback_reports_skipped_transitions(self):
        warnings = []
        video.compose_mp4(self.FRAMES, b"", [], ffmpeg="ffmpeg", runner=_CaptureRunner(fail_first=True), warnings=warnings)
        self.assertEqual(warnings, [{"code": "VIDEO_TRANSITIONS_SKIPPED", "path": "video"}])

    @unittest.skipUnless(HAS_FFMPEG, "ffmpeg가 없다")
    def test_compose_real_ffmpeg_small(self):
        import re
        frames = [Frame(_png("red"), 0, 1000, "cut"), Frame(_png("green"), 1000, 2000, "scene"), Frame(_png("blue"), 2000, 3000, "item")]
        rate = 22050
        wav = video._wav_bytes(b"\x00\x00" * (rate * 3), rate)
        chapters = [{"title": "하나", "start_ms": 0, "end_ms": 1500}, {"title": "둘", "start_ms": 1500, "end_ms": 3000}]
        mp4 = video.compose_mp4(frames, wav, chapters)
        self.assertEqual(mp4[4:8], b"ftyp")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "out.mp4"
            path.write_bytes(mp4)
            info = subprocess.run([video.ffmpeg_path(), "-hide_banner", "-i", str(path)], capture_output=True).stderr.decode("utf-8", "replace")
        self.assertIn("Video: h264", info)
        self.assertIn("24 fps", info)
        self.assertEqual(info.count("Chapter #"), 2)
        h, m, sec = re.search(r"Duration: (\d+):(\d+):([\d.]+)", info).groups()
        self.assertAlmostEqual(int(h) * 3600 + int(m) * 60 + float(sec), 3.0, delta=0.3)


@unittest.skipUnless(HAS_FFMPEG, "ffmpeg가 없다")
class ComposeTests(unittest.TestCase):
    def test_real_ffmpeg_produces_h264_aac_with_chapters(self):
        scenes = SCENES["scenes"][:3]
        pngs = [video.render_scene_png(s, i + 1, 3)[0] for i, s in enumerate(scenes)]
        rate = 22050
        parts = [TimelineTests().audio(1.0, 1), TimelineTests().audio(1.5, 1), TimelineTests().audio(1.0, 1)]
        pcm, spans, _ = video.assemble_timeline(parts, rate)
        chapters = [{"title": s["title"], "start_ms": sp["start_ms"], "end_ms": sp["end_ms"]} for s, sp in zip(scenes, spans)]
        frames = [Frame(png, sp["start_ms"], sp["end_ms"], "cut") for png, sp in zip(pngs, spans)]
        mp4 = video.compose_mp4(frames, video._wav_bytes(pcm, rate), chapters)
        self.assertEqual(mp4[4:8], b"ftyp")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "out.mp4"
            path.write_bytes(mp4)
            info = subprocess.run([video.ffmpeg_path(), "-hide_banner", "-i", str(path)], capture_output=True).stderr.decode("utf-8", "replace")
        self.assertIn("Video: h264", info)
        self.assertIn("1280x720", info)
        self.assertIn("Audio: aac", info)
        self.assertEqual(info.count("Chapter #"), 3)
        for title in ("보험금 지급 안내", "지급 기한", "면책 기간"):
            self.assertIn(title, info)
        self.assertIn("Duration: 00:00:0", info)

    def test_failure_modes(self):
        class Done:
            returncode = 1
        with self.assertRaises(StudioError) as caught:
            video.compose_mp4([Frame(b"x", 0, 1000, "cut")], b"", [], runner=lambda *a, **k: Done())
        self.assertEqual(caught.exception.code, "VIDEO_ENCODE_FAILED")

        def timeout(*a, **k):
            raise subprocess.TimeoutExpired("ffmpeg", 1)
        with self.assertRaises(StudioError) as caught:
            video.compose_mp4([Frame(b"x", 0, 1000, "cut")], b"", [], runner=timeout)
        self.assertEqual(caught.exception.code, "VIDEO_ENCODE_FAILED")
        from unittest import mock
        with mock.patch.object(video, "ffmpeg_path", return_value=None), self.assertRaises(StudioError) as caught:
            video.compose_mp4([Frame(b"x", 0, 1000, "cut")], b"", [], runner=lambda *a, **k: Done())
        self.assertEqual(caught.exception.code, "VIDEO_ENCODER_UNAVAILABLE")


class GeneratorTests(unittest.TestCase):
    def make(self, *, gate=None, client=None, data=None, engine_over=None, composer=None):
        with tempfile.TemporaryDirectory() as directory:
            config = load_config(config_file(directory, **(engine_over or {})))
        self.composed = {}

        def fake_composer(frames, wav, chapters, **kwargs):
            self.composed.update(pngs=[f.png for f in frames], spans=[{"start_ms": f.start_ms, "end_ms": f.end_ms} for f in frames],
                                 wav=wav, chapters=chapters, kwargs=kwargs)
            return b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64
        client = client or FakeClient(seconds=0.4)
        generator = video.VideoOverviewGenerator(FakeReader(), ScriptedLLM(data or PLAN), config, egress_gate=gate,
                                                 client_factory=lambda engine: client, composer=composer or fake_composer)
        return generator, client

    def test_generates_scenes_chapters_cues_and_mp4_asset(self):
        generator, client = self.make()
        result = generator.generate(gen_ctx("video_overview", {"voice_a": "F2"})[0])
        body = result.content["body"]
        self.assertEqual(len(body["scenes"]), 4)
        self.assertEqual(len(body["chapters"]), 4)
        self.assertEqual(body["chapters"][1]["title"], "지급 기한")
        self.assertEqual(body["voice"], "F2")
        self.assertTrue(all(c[1] == "F2" for c in client.calls))
        # speech가 있는 장면은 읽는 형태로 합성하고, 자막은 원문 문장을 쓴다
        self.assertTrue(any("삼 일" in call[0] for call in client.calls))
        self.assertFalse(any("3일 이내에 지급합니다" in call[0] for call in client.calls))
        scene = body["scenes"][1]
        self.assertEqual(scene["start_ms"], body["chapters"][1]["start_ms"])
        self.assertEqual([c["text"] for c in scene["cues"]][0], "보험금은 청구서류를 접수한 날부터 3일 이내에 지급합니다.")
        self.assertGreaterEqual(len(self.composed["pngs"]), 4)   # 자막 경계로 더 나뉜다
        self.assertEqual(self.composed["spans"][-1]["end_ms"], body["duration_ms"])
        asset = result.assets[0]
        self.assertEqual((asset["kind"], asset["content_type"]), ("mp4", "video/mp4"))
        self.assertEqual(result.generated_with["tts_engine"], "supertonic")
        self.assertTrue(client.closed)
        vtt = video.render_vtt(body).decode("utf-8")
        self.assertIn("보험금은 청구서류를 접수한 날부터 3일 이내에 지급합니다.", vtt)

    def test_policy_gate_masking_and_errors(self):
        gate = StubGate(False)
        generator, client = self.make(gate=gate, engine_over={"provider_kind": "external_api"})
        with self.assertRaises(StudioError) as caught:
            generator.generate(gen_ctx("video_overview")[0])
        self.assertEqual(caught.exception.code, "EGRESS_DESTINATION_DENIED")
        self.assertEqual(client.calls, [])
        pii = {**PLAN, "slides": [{**s, "narration": "연락처 010-1234-5678"} if i == 0 else s for i, s in enumerate(PLAN["slides"])]}
        generator, client = self.make(gate=StubGate(True, masked=True), data=pii)
        generator.generate(gen_ctx("video_overview")[0])
        self.assertEqual(client.calls[0][0], "연락처 [전화번호]")
        generator, _ = self.make()
        with self.assertRaises(StudioError) as caught:
            generator.generate(gen_ctx("video_overview", {"voice_a": "M9"})[0])
        self.assertEqual(caught.exception.code, "TTS_VOICE_UNKNOWN")

        class Down(FakeClient):
            def health(self):
                return False
        generator, _ = self.make(client=Down())
        with self.assertRaises(StudioError) as caught:
            generator.generate(gen_ctx("video_overview")[0])
        self.assertEqual(caught.exception.code, "TTS_ENGINE_UNREACHABLE")

        class Broken(FakeClient):
            def synthesize(self, *a):
                raise TtsError("TTS_ENGINE_AUTH_FAILED")
        generator, _ = self.make(client=Broken())
        with self.assertRaises(StudioError) as caught:
            generator.generate(gen_ctx("video_overview")[0])
        self.assertEqual(caught.exception.code, "TTS_ENGINE_AUTH_FAILED")

    def test_no_encoder_blocks_generation(self):
        from unittest import mock
        generator, client = self.make()
        with mock.patch.object(video, "ffmpeg_path", return_value=None):
            with self.assertRaises(StudioError) as caught:
                generator.generate(gen_ctx("video_overview")[0])
        self.assertEqual(caught.exception.code, "VIDEO_ENCODER_UNAVAILABLE")
        self.assertEqual(client.calls, [])



class VideoOutlineConfirmTests(unittest.TestCase):
    """생성 전 구성 확인(WO-N1 NB3-F1): 장면 목록에서 멈추면 TTS·화면 그리기·MP4 합성을 하지 않는다."""

    def make(self, data=PLAN, *, llm=None):
        with tempfile.TemporaryDirectory() as directory:
            config = load_config(config_file(directory))
        self.factory_calls = 0
        self.composed = []
        self.client = FakeClient(seconds=0.4)

        def factory(engine):
            self.factory_calls += 1
            return self.client

        def composer(frames, wav, chapters, **kwargs):
            self.composed.append(chapters)
            return b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64
        self.llm = llm or ScriptedLLM(data)
        return video.VideoOverviewGenerator(FakeReader(), self.llm, config, client_factory=factory, composer=composer)

    def test_confirmation_stops_at_the_scene_list_without_tts_render_or_mp4(self):
        from unittest import mock
        generator = self.make()
        with mock.patch.object(video, "ffmpeg_path", return_value="ffmpeg"),                 mock.patch.object(video, "render_scene_png", side_effect=AssertionError("render called")):
            result = generator.generate(gen_ctx("video_overview", {"confirm_outline": "yes"})[0])
        body = result.content["body"]
        self.assertEqual(body["scenes"], [])
        self.assertEqual([(s["title"], s["narration_summary"]) for s in body["outline_review"]],
                         [(s["headline"], s["narration"]) for s in PLAN["slides"]])
        self.assertEqual(body["outline_review"][1]["bullets"], ["기한: 접수일부터 3일 이내", "한도: 한도 1,000,000원"])
        self.assertEqual((self.factory_calls, self.client.calls, self.composed), (0, [], []))
        self.assertEqual(result.assets, ())
        self.assertNotIn("tts_engine", result.generated_with)
        self.assertEqual(len(self.llm.prompts), 1)

    def test_confirmed_list_skips_scene_writing_and_keeps_the_titles(self):
        import json
        from unittest import mock
        confirmed = {"title": "고친 영상", "scenes": [
            {"title": "시작", "narration_summary": "보험금 지급 안내를 시작합니다."},
            {"title": "고친 지급 기한", "narration_summary": "보험금은 3일 이내에 지급합니다.", "bullets": ["3일 이내"]},
            {"title": "새 정리", "narration_summary": ""}]}
        generator = self.make(llm=ScriptedLLM())  # 응답이 없으므로 장면 생성을 다시 부르면 실패한다
        settings = {"confirm_outline": "no", "confirmed_outline": json.dumps(confirmed, ensure_ascii=False)}
        with mock.patch.object(video, "ffmpeg_path", return_value="ffmpeg"):
            result = generator.generate(gen_ctx("video_overview", settings)[0])
        body = result.content["body"]
        self.assertEqual(self.llm.prompts, [])
        self.assertEqual([s["title"] for s in body["scenes"]], ["시작", "고친 지급 기한", "새 정리"])
        self.assertEqual([c["title"] for c in body["chapters"]], ["시작", "고친 지급 기한", "새 정리"])
        self.assertEqual([c["title"] for c in self.composed[0]], ["시작", "고친 지급 기한", "새 정리"])
        self.assertEqual([s["visual"] for s in body["scenes"]], ["cover", "text", "text"])
        self.assertEqual(body["scenes"][1]["bullets"], ["3일 이내"])
        self.assertEqual(body["title"], "고친 영상")
        self.assertIn("보험금은 3일 이내에 지급합니다.", [call[0] for call in self.client.calls])
        self.assertIn("NARRATION_FALLBACK", [w["code"] for w in result.warnings])
        self.assertNotIn("outline_review", body)
        self.assertEqual(result.assets[0]["kind"], "mp4")

    def test_cancel_after_confirmation_spends_no_tts(self):
        import json
        from unittest import mock
        generator = self.make(llm=ScriptedLLM())
        settings = {"confirmed_outline": json.dumps({"scenes": [{"title": "하나", "narration_summary": "하나입니다."}]}, ensure_ascii=False)}

        def cancelled():
            raise StudioError("STUDIO_CANCELLED", 409)
        with mock.patch.object(video, "ffmpeg_path", return_value="ffmpeg"), self.assertRaises(StudioError) as caught:
            generator.generate(gen_ctx("video_overview", settings, cancel=cancelled)[0])
        self.assertEqual(caught.exception.code, "STUDIO_CANCELLED")
        self.assertEqual((self.client.calls, self.composed), ([], []))

    def test_confirmation_off_is_the_existing_full_flow(self):
        from unittest import mock
        generator = self.make()
        with mock.patch.object(video, "ffmpeg_path", return_value="ffmpeg"):
            result = generator.generate(gen_ctx("video_overview", {"confirm_outline": "no"})[0])
        self.assertEqual(len(result.content["body"]["scenes"]), 4)
        self.assertNotIn("outline_review", result.content["body"])
        self.assertEqual(self.factory_calls, 1)
        self.assertEqual(len(self.composed), 1)


def _fake_slide_pngs(pptx, **_kwargs):
    """디자인 그림 도구 대신: 덱 장 수만큼 서로 다른 색 그림."""
    from pptx import Presentation
    count = len(Presentation(io.BytesIO(pptx)).slides)
    return [_png((10 * (index % 25), 100, 200)) for index in range(count)]


SLIDES_BODY = {"title": "슬라이드 발표", "slides": [
    {**_plan_scene("cover", "발표 표지", [], "", ["S1"]), "notes": "표지 노트입니다."},
    {**_plan_scene("cards", "핵심 두 가지", [_item("기한", "3일 이내"), _item("면책", "90일")], "", ["S2"]), "notes": "둘째 장 노트입니다."}]}
for _slide in SLIDES_BODY["slides"]:
    _slide.pop("narration")
_EVIDENCE_ROW = {"source_version_id": "ver-7", "evidence_span_id": None, "locator_kind": "page", "locator_value": "1",
                 "quote_sha256": "a" * 64, "origin": "notebook_source", "external_ref": None}
# 슬라이드 리비전에 저장된 근거·소스(slides_loader가 돌려주는 모양). S3은 장면이 쓰지 않는다.
SLIDES_STORED = {"body": SLIDES_BODY, "revision_no": 3,
                 "sources": [{"source_version_id": "ver-7", "source_id": "src-7", "content_digest_sha256": "d7"},
                             {"source_version_id": "ver-8", "source_id": "src-8", "content_digest_sha256": "d8"},
                             {"source_version_id": "ver-9", "source_id": "src-9", "content_digest_sha256": "d9"}],
                 "evidence": [{**_EVIDENCE_ROW, "ref_id": "S1"}, {**_EVIDENCE_ROW, "ref_id": "S2", "source_version_id": "ver-8"},
                              {**_EVIDENCE_ROW, "ref_id": "S3", "source_version_id": "ver-9"}]}


class _VideoHarness:
    """동영상 생성기 시험 도구(시험 없음): 가짜 TTS·합성기·그림 도구."""

    def make(self, *, llm=None, slides_loader=None):
        with tempfile.TemporaryDirectory() as directory:
            config = load_config(config_file(directory))
        self.events, self.composed = [], {}
        self.client = FakeClient(seconds=0.4)

        def composer(frames, wav, chapters, **kwargs):
            self.events.append("compose")
            self.composed.update(frames=list(frames), chapters=chapters, kwargs=kwargs)
            return b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64
        self.llm = llm or ScriptedLLM(PLAN)
        return video.VideoOverviewGenerator(FakeReader(), self.llm, config, client_factory=lambda engine: self.client,
                                            composer=composer, slides_loader=slides_loader)

    def ctx(self, settings=None):
        from daon2_user_api.studio_v2_generation import GenerationContext
        from test_studio_v2_generation import CTX
        return GenerationContext(CTX, "sv2-x", "video_overview", None, settings or {}, ("sv-1",), "", "ko", "create",
                                 lambda pct, note: self.events.append(("progress", note)), lambda: self.events.append("cancel"))

    def run_generator(self, generator, settings=None):
        from unittest import mock
        from daon2_user_api import studio_video_frames
        with mock.patch.object(video, "ffmpeg_path", return_value="ffmpeg"), \
                mock.patch.object(studio_video_frames, "slide_pngs", _fake_slide_pngs):
            return generator.generate(self.ctx(settings))


class VideoGeneratorV2Tests(_VideoHarness, unittest.TestCase):
    """동영상 생성기 v2(디자인 2단계 작업 5): 디자인 장면·움직임 설정·슬라이드에서 만들기."""

    def test_short_or_coached_plan_is_asked_once_more(self):
        """모델이 한두 장면만 쓰거나 발표자에게 이르는 내레이션을 쓰면(2026-12-15 실제 모델 답) 한 번만 다시 묻는다."""
        coached = {**PLAN, "slides": [*PLAN["slides"][:3], {**PLAN["slides"][3], "narration": "숫자를 그대로 말씀하시면 됩니다."}]}
        for first in ({**PLAN, "slides": PLAN["slides"][:2]}, coached):
            llm = ScriptedLLM(first, PLAN)
            body = self.run_generator(self.make(llm=llm)).content["body"]
            self.assertEqual([s["narration"] for s in body["scenes"]], [s["narration"] for s in PLAN["slides"]])
            self.assertEqual(len(llm.prompts), 2)

    def test_long_title_and_numbered_steps_are_asked_once_for_short_words(self):
        """2026-12-15 실제 동영상: 단계 이름이 「1」·「2」·「3」뿐이었고, 제목이 길면 두 줄이 된다. 내레이션은 그대로 둔다."""
        long = "상담 이력 통합부터 규정 검색, 답변 초안 추천, 확인, 품질 관리까지 여섯 기능으로 구성한다"
        steps = {**PLAN["slides"][2], "visual": "steps", "headline": long, "items": [
            _item(str(n), "청구서류 접수일부터 3일 이내에 보험금을 지급하는 절차") for n in (1, 2, 3)]}
        short = {"items": [{"id": "2:headline", "text": "접수부터 지급까지 세 단계다"},
                           *({"id": f"2:items.{k}.title", "text": t} for k, t in enumerate(("서류 접수", "심사", "지급")))]}
        llm = ScriptedLLM({**PLAN, "slides": [*PLAN["slides"][:2], steps, PLAN["slides"][3]]}, short)
        scene = self.run_generator(self.make(llm=llm)).content["body"]["scenes"][2]
        self.assertEqual((scene["headline"], scene["title"]), ("접수부터 지급까지 세 단계다",) * 2)
        self.assertEqual([item["title"] for item in scene["items"]], ["서류 접수", "심사", "지급"])
        self.assertTrue(scene["bullets"][0].startswith("서류 접수"))
        self.assertEqual((scene["narration"], len(llm.prompts)), (PLAN["slides"][2]["narration"], 2))

    def test_video_generator_v2_body_and_assets(self):
        result = self.run_generator(self.make())
        self.assertEqual(result.content["schema"], "studio.video.v2")
        body = result.content["body"]
        self.assertEqual(body["video"], {"width": 1280, "height": 720, "fps": 24, "burned_subtitles": True, "transitions": True,
                                         "item_reveal": True})
        self.assertEqual(len(body["scenes"]), 4)
        for scene in body["scenes"]:
            for key in ("visual", "headline", "title", "bullets", "cues", "start_ms", "end_ms", "narration"):
                self.assertIn(key, scene)
        self.assertEqual(body["scenes"][1]["visual"], "cards")
        self.assertEqual(body["scenes"][1]["title"], "지급 기한")
        self.assertEqual([c["title"] for c in body["chapters"]], ["보험금 지급 안내", "지급 기한", "면책 기간", "요약"])
        self.assertEqual(body["duration_ms"], body["scenes"][-1]["end_ms"])
        self.assertNotIn("from_slides_output_id", body)
        self.assertNotIn("VIDEO_DESIGN_UNAVAILABLE", [w["code"] for w in result.warnings])
        # 장면 전환·항목 등장·자막으로 장면보다 구간이 많고, 첫 구간은 바로 시작한다
        frames = self.composed["frames"]
        self.assertGreater(len(frames), 4)
        self.assertEqual(frames[0].transition, "cut")
        self.assertIn("scene", {f.transition for f in frames})
        self.assertIn("item", {f.transition for f in frames})
        self.assertEqual(frames[-1].end_ms, body["duration_ms"])
        self.assertIs(self.composed["kwargs"]["transitions"], True)
        self.assertEqual(result.assets[0]["kind"], "mp4")
        self.assertIn("보험금은 청구서류를 접수한 날부터 3일 이내에 지급합니다.", video.render_vtt(body).decode("utf-8"))
        # 합성 직전에 진행 알림(작업 점유 연장)과 취소 확인을 한다
        at = self.events.index("compose")
        self.assertEqual(self.events[at - 2:at], [("progress", "영상 합성"), "cancel"])
        self.assertLess(self.events.index(("progress", "장면 그림")), at)

    def test_video_generator_motion_off_settings(self):
        settings = {"scene_transition": "off", "item_reveal": "off", "subtitles": "off"}
        result = self.run_generator(self.make(), settings)
        body = result.content["body"]
        self.assertIs(self.composed["kwargs"]["transitions"], True)   # 합성기는 구간 전환 종류로 정한다(모두 cut)
        frames = self.composed["frames"]
        self.assertEqual(len(frames), len(body["scenes"]))
        self.assertEqual({f.transition for f in frames}, {"cut"})
        self.assertEqual([(f.start_ms, f.end_ms) for f in frames], [(s["start_ms"], s["end_ms"]) for s in body["scenes"]])
        self.assertEqual(body["video"], {"width": 1280, "height": 720, "fps": 24, "burned_subtitles": False, "transitions": False,
                                         "item_reveal": False})
        self.assertTrue(body["scenes"][1]["cues"])   # 자막 얹기를 꺼도 자막 파일(VTT)은 남는다

    def test_compose_gets_a_heartbeat_tick_and_reports_warnings(self):
        from unittest import mock
        generator = self.make()

        def composer(frames, wav, chapters, **kwargs):
            self.events.append("compose")
            kwargs["tick"]()
            kwargs["warnings"].append({"code": "VIDEO_TRANSITIONS_SKIPPED", "path": "video"})
            return b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64
        generator._composer = composer
        with mock.patch.object(video, "TICK_SECONDS", 0):
            result = self.run_generator(generator)
        at = self.events.index("compose")
        self.assertIn(("progress", "영상 합성"), self.events[at + 1:])
        self.assertIn("cancel", self.events[at + 1:])
        self.assertIn("VIDEO_TRANSITIONS_SKIPPED", [w["code"] for w in result.warnings])

    def test_scene_transitions_off_keeps_item_fades(self):
        # 장면 전환만 끄면 장면 경계는 cut이지만 항목 등장(250ms)은 남아야 한다 → 합성기에는 늘 transitions=True
        result = self.run_generator(self.make(), {"scene_transition": "off"})
        self.assertIs(self.composed["kwargs"]["transitions"], True)
        kinds = {f.transition for f in self.composed["frames"]}
        self.assertIn("item", kinds)
        self.assertNotIn("scene", kinds)
        self.assertFalse(result.content["body"]["video"]["transitions"])

    def test_video_generator_from_slides_uses_notes_without_llm(self):
        calls = []

        def loader(context, output_id, revision):
            calls.append((context.notebook_id, output_id, revision))
            return SLIDES_STORED

        class NoKnowledge:   # 지식이 연결돼 있어도 슬라이드 경로는 팩(계획 단위 LLM 호출)을 만들지 않아야 한다
            def __getattr__(self, name):
                raise AssertionError(f"knowledge.{name} called")

        class NoReader:
            def read(self, *a, **k):
                raise AssertionError("source reader called")
        generator = self.make(llm=ScriptedLLM(), slides_loader=loader)   # 응답이 없으므로 LLM을 부르면 실패한다
        generator._knowledge = NoKnowledge()
        generator._reader = NoReader()
        result = self.run_generator(generator, {"from_slides_output_id": "sv2-slides", "from_slides_revision": 3, "confirm_outline": "yes"})
        body = result.content["body"]
        self.assertEqual(self.llm.prompts, [])
        self.assertEqual(calls, [("notebook-1", "sv2-slides", 3)])   # 고정한 리비전을 그대로 읽는다
        self.assertEqual(result.content["schema"], "studio.video.v2")
        self.assertEqual([s["narration"] for s in body["scenes"]], ["표지 노트입니다.", "둘째 장 노트입니다."])
        self.assertEqual([s["headline"] for s in body["scenes"]], ["발표 표지", "핵심 두 가지"])
        self.assertEqual(body["from_slides_output_id"], "sv2-slides")
        self.assertNotIn("outline_review", body)   # 슬라이드에서 만들 때는 장면 목록 확인을 쓰지 않는다
        self.assertEqual([call[0] for call in self.client.calls], ["표지 노트입니다.", "둘째 장 노트입니다."])
        self.assertEqual(result.assets[0]["kind"], "mp4")
        self.assertEqual(result.generated_with["from_slides_revision"], 3)

    def test_from_slides_evidence_and_sources_are_the_slide_rows_for_used_refs(self):
        generator = self.make(llm=ScriptedLLM(), slides_loader=lambda context, output_id, revision: SLIDES_STORED)
        result = self.run_generator(generator, {"from_slides_output_id": "sv2-slides", "from_slides_revision": 3})
        # 장면이 쓰는 S1·S2만, 슬라이드에 저장된 행 그대로(쓰지 않은 S3는 빠진다)
        self.assertEqual(list(result.evidence), SLIDES_STORED["evidence"][:2])
        self.assertEqual(list(result.sources), SLIDES_STORED["sources"][:2])   # 근거가 가리키는 소스만

    def test_from_slides_loader_missing_is_input_invalid(self):
        for loader in (None, lambda context, output_id, revision: None):
            generator = self.make(llm=ScriptedLLM(), slides_loader=loader)
            with self.assertRaises(StudioError) as caught:
                self.run_generator(generator, {"from_slides_output_id": "sv2-slides"})
            self.assertEqual((caught.exception.code, caught.exception.status), ("STUDIO_INPUT_INVALID", 400))
            self.assertEqual((self.client.calls, self.llm.prompts, self.composed), ([], [], {}))


class _ParamRows:
    def __init__(self, row):
        self._row = row

    def fetchone(self):
        return None if isinstance(self._row, list) else self._row

    def fetchall(self):
        return self._row if isinstance(self._row, list) else []


class _ParamConnection:
    """가짜 연결: SQL과 인자를 남기고 미리 정한 행을 차례로 돌려준다(목록이면 fetchall 결과)."""
    def __init__(self, rows):
        self.rows, self.statements, self.calls = list(rows), [], []

    def execute(self, sql, params=None):
        self.statements.append(sql)
        self.calls.append((sql, params))
        return _ParamRows(self.rows.pop(0) if self.rows else None)

    def jsonb(self, prefix):
        """prefix로 시작하는 SQL에 넘긴 Jsonb 인자 값들."""
        return [getattr(p, "obj", None) for sql, params in self.calls if sql.startswith(prefix) for p in (params or ())
                if hasattr(p, "obj")]


class VideoFromSlidesEnqueueTests(unittest.TestCase):
    """산출물 만들기·다시 만들기: from_slides_output_id는 같은 노트북의 완성된 v2 슬라이드여야 하고, 그 슬라이드의 소스를 그대로 쓰며
    확인한 리비전을 고정한다."""
    SLIDES_ID = "sv2-" + "s" * 32
    VIDEO_ID = "sv2-" + "v" * 32
    V2 = ({"schema": "studio.slides.v2", "body": SLIDES_BODY},)

    def head(self, *, type_id="slides", status="completed", versions=("ver-7", "ver-8"), revision=2, settings=None, output_id=None):
        from datetime import datetime, timezone
        from test_studio_v2_generation import CTX
        now = datetime(2026, 12, 10, tzinfo=timezone.utc)
        return (output_id or self.SLIDES_ID, type_id, None, "슬라이드", status, None, settings or {}, list(versions), revision,
                CTX.actor_id, now, now)

    def repo(self, rows):
        from test_data_aggregation_type import _repo
        repo, store = _repo()
        store.connection = _ParamConnection(rows)
        return repo, store

    def enqueue(self, rows, settings=None):
        from unittest import mock
        from test_studio_v2_generation import CTX
        from daon2_user_api import studio_v2_postgres
        repo, store = self.repo([None, *rows])   # 첫 조회는 같은 요청 재전송 확인(없음)
        request = {"type_id": "video_overview", "settings": settings or {"from_slides_output_id": self.SLIDES_ID},
                   "source_version_ids": ["ver-1"]}

        def call():
            with mock.patch.object(studio_v2_postgres, "is_available", return_value=True):
                return repo.enqueue(CTX, request, "video-from-slides-0001")
        return repo, store, call

    def test_from_slides_rejects_missing_incomplete_or_v1(self):
        from test_data_aggregation_type import _writes
        cases = {
            "missing": [None],
            "incomplete": [self.head(status="generating")],
            "v1": [self.head(), ({"schema": "studio.slides.v1", "body": {"slides": [{"title": "가"}]}},)],
            "not slides": [self.head(type_id="report"), self.V2],
            "outline review": [self.head(), ({"schema": "studio.slides.v2", "body": {"slides": [], "outline_review": [{"title": "가"}]}},)],
        }
        for name, rows in cases.items():
            repo, store, call = self.enqueue(rows)
            with self.assertRaises(StudioError, msg=name) as caught:
                call()
            self.assertEqual((caught.exception.code, caught.exception.status), ("STUDIO_INPUT_INVALID", 400), name)
            self.assertEqual(_writes(store), [], name)

    def test_from_slides_uses_the_slide_sources_and_pins_the_revision(self):
        # 사용자가 보낸 리비전 번호는 무시하고 지금 확인한 리비전(2)을 고정한다
        repo, store, call = self.enqueue([self.head(revision=2), self.V2],
                                         settings={"from_slides_output_id": self.SLIDES_ID, "from_slides_revision": 1})
        receipt = call()
        self.assertEqual(receipt["status"], "queued")
        self.assertEqual(repo.scoped, [["ver-7", "ver-8"]])   # 요청한 ver-1이 아니라 슬라이드의 소스
        stored = store.connection.jsonb("INSERT INTO studio_v2_outputs")[0]
        job = store.connection.jsonb("INSERT INTO studio_v2_jobs")[0]
        self.assertEqual(stored["from_slides_revision"], 2)
        self.assertEqual(job["settings"]["from_slides_revision"], 2)
        self.assertEqual(job["source_version_ids"], ["ver-7", "ver-8"])
        revision_query = next(params for sql, params in store.connection.calls if "FROM studio_v2_revisions" in sql)
        self.assertEqual(revision_query[-1], 2)

    def test_slides_for_video_reads_the_pinned_revision_with_its_evidence(self):
        from test_studio_v2_generation import CTX
        source_rows = [(r["source_version_id"], r["source_id"], r["content_digest_sha256"]) for r in SLIDES_STORED["sources"]]
        evidence_rows = [(r["ref_id"], r["source_version_id"], r["evidence_span_id"], r["locator_kind"], r["locator_value"],
                          r["quote_sha256"], r["origin"], r["external_ref"]) for r in SLIDES_STORED["evidence"]]
        repo, store = self.repo([self.head(revision=4), self.V2, source_rows, evidence_rows, (b'{"version":1}',)])
        loaded = repo.slides_for_video(CTX, self.SLIDES_ID, 3)
        self.assertEqual(loaded, {"body": SLIDES_BODY, "revision_no": 3, "illustrations": b'{"version":1}',
                                  "sources": SLIDES_STORED["sources"], "evidence": SLIDES_STORED["evidence"]})
        # 리비전 본문·소스·근거·그림 묶음 모두 고정한 3번을 읽는다
        self.assertEqual([params[-1] for sql, params in store.connection.calls[1:]], [3, 3, 3, 3])
        self.assertIn("kind='json'", store.connection.calls[-1][0])
        for rows, revision in (([self.head(status="failed")], None), ([None], None), ([self.head(revision=2)], 3)):
            repo, _ = self.repo(rows)
            self.assertIsNone(repo.slides_for_video(CTX, self.SLIDES_ID, revision))   # 실패·없음·아직 없는 리비전

    def regenerate(self, stored_settings, override, rows=()):
        from test_studio_v2_generation import CTX
        video = self.head(type_id="video_overview", settings=stored_settings, output_id=self.VIDEO_ID, revision=1)
        repo, store = self.repo([video, None, *rows])   # 출력 행, 같은 다시 만들기 재전송 확인(없음)
        return repo, store, (lambda: repo.regenerate(CTX, self.VIDEO_ID, override, "video-regen-key-0001"))

    def test_regenerate_with_a_different_slide_is_rejected(self):
        from test_data_aggregation_type import _writes
        pinned = {"from_slides_output_id": self.SLIDES_ID, "from_slides_revision": 2}
        other = "sv2-" + "o" * 32
        for stored, override in ((pinned, {"from_slides_output_id": other}), ({}, {"from_slides_output_id": self.SLIDES_ID})):
            repo, store, call = self.regenerate(stored, override)
            with self.assertRaises(StudioError) as caught:
                call()
            self.assertEqual((caught.exception.code, caught.exception.status), ("STUDIO_INPUT_INVALID", 400))
            self.assertEqual(_writes(store), [])

    def test_regenerate_with_the_same_slide_repins_the_latest_revision(self):
        pinned = {"from_slides_output_id": self.SLIDES_ID, "from_slides_revision": 2}
        repo, store, call = self.regenerate(pinned, {"subtitles": "off", "from_slides_revision": 1}, [self.head(revision=5), self.V2])
        self.assertEqual(call()["status"], "queued")
        updated = store.connection.jsonb("UPDATE studio_v2_outputs")[0]
        job = store.connection.jsonb("INSERT INTO studio_v2_jobs")[0]
        self.assertEqual((updated["from_slides_revision"], updated["subtitles"]), (5, "off"))
        self.assertEqual(job["settings"]["from_slides_revision"], 5)


if __name__ == "__main__":
    unittest.main()


class VideoIllustrationTests(_VideoHarness, unittest.TestCase):
    """삽화(디자인 3단계 작업 6): 슬라이드에서 만든 동영상은 그림 묶음을 다시 쓰고, 단독 편집형은 장면에 그린다."""

    def capture_decks(self):
        from unittest import mock
        from daon2_user_api import studio_video_frames
        self.decks = []
        original = studio_video_frames.deck_pptx

        def deck(body, illustrations=None, **sizes):
            self.decks.append([dict(slide) for slide in body["slides"]])
            return original(body, illustrations, **sizes)
        return mock.patch.object(studio_video_frames, "deck_pptx", deck)

    def test_video_from_slides_reuses_bundle_no_draw(self):
        from daon2_user_api.studio_illustrations import bundle_meta, pack_illustrations
        from test_pptx_layouts import _png
        from test_studio_v2_generation import FakeImageService, FakeSettingsStore
        png = _png()
        stored = {**SLIDES_STORED, "illustrations": pack_illustrations({0: png, 9: png}, bundle_meta(SLIDES_BODY["slides"]))}
        generator = self.make(llm=ScriptedLLM(), slides_loader=lambda context, output_id, revision: stored)
        service = FakeImageService()
        generator.set_images(service, FakeSettingsStore())
        with self.capture_decks():
            result = self.run_generator(generator, {"from_slides_output_id": "sv2-slides", "from_slides_revision": 3})
        self.assertEqual((service.client_calls, service.client_obj.draws), (0, 0))
        specs = [spec for deck in self.decks for spec in deck]
        self.assertTrue(any(spec.get("illustration") == png and spec["headline"] == "발표 표지" for spec in specs))
        self.assertFalse(any("illustration" in spec for spec in specs if spec["headline"] != "발표 표지"))
        self.assertEqual([a["kind"] for a in result.assets], ["mp4"])
        self.assertNotIn("illustration", result.generated_with)
        self.assertFalse(any("illustration" in scene for scene in result.content["body"]["scenes"]))

    def test_standalone_editable_video_draws_scenes_and_stores_bundle(self):
        from daon2_user_api.studio_illustrations import unpack_illustrations
        from test_studio_v2_generation import FakeImageService, FakeSettingsStore
        prompts = {"illustrations": [{"index": i, "prompt": f"scene {i}"} for i in range(4)]}
        generator = self.make(llm=ScriptedLLM(PLAN, prompts))
        service = FakeImageService()
        generator.set_images(service, FakeSettingsStore())
        with self.capture_decks():
            result = self.run_generator(generator, {"expression": "editable", "illustrate": "all", "art_style": "clean"})
        self.assertEqual(service.client_obj.draws, 4)
        self.assertEqual([a["kind"] for a in result.assets], ["mp4", "json"])
        self.assertEqual(sorted(unpack_illustrations(result.assets[1]["content"], 4)), [0, 1, 2, 3])
        self.assertEqual(result.generated_with["illustration"]["prompts"], ["scene 0", "scene 1", "scene 2", "scene 3"])
        self.assertTrue(all("illustration" in spec for deck in self.decks for spec in deck))
        self.assertFalse(any("illustration" in scene for scene in result.content["body"]["scenes"]))
        # 그림은 내레이션 합성 전에 그린다
        notes = [event[1] for event in self.events if isinstance(event, tuple)]
        self.assertLess(notes.index("그림 4/4"), next(i for i, n in enumerate(notes) if n.startswith("내레이션 합성")))

    def test_standalone_video_over_cap_pauses_with_choice(self):
        from test_studio_v2_generation import FakeImageService, FakeSettingsStore
        generator = self.make()
        service = FakeImageService()
        generator.set_images(service, FakeSettingsStore(max_images=2, org_max=3))
        result = self.run_generator(generator, {"expression": "editable", "illustrate": "all"})
        body = result.content["body"]
        self.assertEqual(body["illustration_choice"], {"wanted": 4, "max": 2, "org_max": 3})
        self.assertEqual((len(body["outline_review"]), body["scenes"]), (4, []))
        self.assertEqual((service.client_obj.draws, self.client.calls, self.composed), (0, [], {}))

    def test_scene_made_up_outside_the_sources_is_asked_again_and_the_better_plan_is_used(self):
        made_up = _plan_scene("cards", "동네마당 행사 참여가 공동체 가입으로 이어진다",
                              [_item("버드나무 모임", "이웃이 동네마당 행사에서 함께 결심했다"), _item("느티나무 모임", "이웃이 다음 행사에도 찾아왔다")],
                              "버드나무 이웃이 늘었습니다.", ["S28"])
        fixed = _plan_scene("cards", "보험금 지급 한도", [_item("지급 한도", "한도는 사고당 1,000,000원으로 정한다"), _item("지급 기한", "접수일부터 3일 이내에 지급한다")], "한도는 사고당 1,000,000원입니다.", ["S1"])
        bad, good = ({**PLAN, "slides": [*PLAN["slides"][:2], one, *PLAN["slides"][2:]]} for one in (made_up, fixed))
        generator = self.make(llm=ScriptedLLM(bad, good))
        generator._reader = FakeReader((source(texts=(TEXT_A, TEXT_B * 25)),))  # 짧은 소스는 판단하지 않는다
        result = self.run_generator(generator)
        self.assertEqual([s["headline"] for s in result.content["body"]["scenes"]], [s["headline"] for s in good["slides"]])
        self.assertEqual(len(self.llm.prompts), 2)
