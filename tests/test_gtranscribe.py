"""Offline contract tests for the shared CLI and the editor's existing transcript format."""
import contextlib
import functools
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "tools")]
import editor
import gtranscribe as gt


def google_part(word, start, end, speaker):
    return {"audioTranscription": {"text": word, "languageCode": "zh-CN", "speakerLabel": speaker,
            "words": [{"word": word, "startOffset": start, "endOffset": end}]}}


BLOCKS = [google_part("你好", "0s", "0.2s", "spk:0"), google_part("Etsy", "0.3s", "0.6s", "spk:1")]
GOOGLE = {"candidates": [{"finishReason": "STOP", "content": {"parts": BLOCKS}}],
          "usageMetadata": {"promptTokenCount": 20, "candidatesTokenCount": 3}}


class TranscriptionTests(unittest.TestCase):
    def test_video_and_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            source = directory / "talk.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=32x32:d=1",
                            "-f", "lavfi", "-i", "sine=duration=1", "-shortest", str(source)], check=True)
            vocab = directory / "vocab"
            vocab.write_text("# test\nEtsy\nEtsy\n")
            options = SimpleNamespace(lang="zh-CN", speakers=True, vocab=vocab)
            handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=tmp)
            with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                self.addCleanup(thread.join, 2)
                try:
                    for value in (str(source), f"http://127.0.0.1:{server.server_port}/talk.mp4"):
                        with patch.object(gt, "post", return_value=GOOGLE) as post, \
                             patch.object(gt, "USAGE", directory / "usage"), \
                             patch.dict(os.environ, {"GEMINI_API_KEY": "fixture"}):
                            result = gt.transcribe(value, options, directory)
                            cfg = post.call_args.args[2]["generationConfig"]["audioTranscriptionConfig"]
                            self.assertEqual(cfg, {"wordTimestamp": True, "diarization": True, "mode": "VERBATIM",
                                                   "customVocabulary": ["Etsy"], "languageCodes": ["zh-CN"]})
                            self.assertEqual(result["segments"][1]["speaker"], "spk:1")
                            self.assertEqual(result["words"][1], {"w": "Etsy", "start": .3, "end": .6})
                    self.assertEqual(len((directory / "usage").read_text().splitlines()), 2)
                finally:
                    server.shutdown()

    def test_router_after_invalid_google_alignment(self):
        partial = {"candidates": [{"finishReason": "STOP", "content": {"parts": [
            {"audioTranscription": {"text": "missing alignment"}}]}}]}
        router = {"text": "你好", "language": "zh", "words": [{"word": "你好", "start": 0, "end": .1,
                  "speaker": 0}], "usage": {"cost": .001}}
        options = SimpleNamespace(lang="zh-CN", speakers=True)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "GEMINI_API_KEY": "test", "OPENROUTER_API_KEY": "test"}):
            p = Path(tmp) / "clip"
            p.write_bytes(b"fixture")
            usage = Path(tmp) / "usage"
            with patch.object(gt, "USAGE", usage), patch.object(gt, "post", side_effect=[partial, router]) as post:
                result = gt.recognize(p, .2, options, ["Etsy"])
            self.assertEqual(result[2][0]["speaker"], 0)
            self.assertEqual(post.call_args.args[2]["model"], "google/gemini-transcribe-1")
            entries = [json.loads(x) for x in usage.read_text().splitlines()]
            self.assertEqual([entry["provider"] for entry in entries], ["google", "openrouter"])
            self.assertEqual(entries[1]["estimated_usd"], .001)

    def test_editor_entry_point_and_fallback(self):
        phrase, _, segments, words = gt.unpack("google", GOOGLE, True, 1)
        data = {"text": phrase, "language": "zh-CN", "segments": segments, "words": words}
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            root = Path(tmp)
            d = root / "testclip1"
            d.mkdir()
            (d / "meta.json").write_text('{"source":"source.mp4"}')
            stack.enter_context(patch.object(editor, "VIDEOS", root))
            stack.enter_context(patch.dict(os.environ, {"DOUYIN_TRANSCRIBE_ENGINE": gt.MODEL}))
            response = SimpleNamespace(stdout=json.dumps(data).encode())
            with patch.object(editor.subprocess, "run", return_value=response):
                out = editor.transcribe(d.name)
            self.assertEqual([(s["w0"], s["w1"]) for s in out["segments"]], [(0, 0), (1, 1)])
            self.assertIn("Etsy", editor.transcript_text(out))
            with patch.object(editor.subprocess, "run", side_effect=FileNotFoundError), \
                 patch.object(editor, "_whisper_transcript", return_value=out) as legacy:
                self.assertEqual(editor.transcribe(d.name), out)
                legacy.assert_called_once()
            self.assertEqual(json.loads((d / "transcript.json").read_text()), out)


if __name__ == "__main__":
    unittest.main()
