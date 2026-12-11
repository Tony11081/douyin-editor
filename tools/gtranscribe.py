#!/usr/bin/python3
"""Transcribe local media or an HTTP(S) download with Gemini Transcribe 1."""
import argparse
import base64
import datetime
import fcntl
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib import error, request
from urllib.parse import urlsplit

MODEL = "gemini-transcribe-1"
GOOGLE = "https://generativelanguage.googleapis.com/v1beta/models/"
ROUTER = "https://openrouter.ai/api/v1/audio/transcriptions"
USAGE = Path(os.environ.get("GTRANSCRIBE_USAGE", "/opt/gtranscribe/usage.jsonl"))
VOCAB = "/opt/gtranscribe/vocab.txt"


class TranscriptionError(ValueError):
    pass


def vocabulary(path):
    terms = [line.strip() for line in Path(path).read_text(encoding="utf-8-sig").splitlines()
             if line.strip() and not line.lstrip().startswith("#")]
    terms = list(dict.fromkeys(terms))
    if len(terms) > 1000:
        raise TranscriptionError("vocabulary exceeds 1000 terms")
    return terms


def post(url, headers, data):
    req = request.Request(url, data=json.dumps(data).encode(), headers={
        "Content-Type": "application/json", **headers})
    with request.urlopen(req, timeout=300) as response:
        return json.load(response)


def google(audio, key, lang, terms, speakers):
    config = {"mode": "VERBATIM", "wordTimestamp": True, "diarization": speakers,
              "customVocabulary": terms}
    if lang:
        config["languageCodes"] = [lang]
    return post(GOOGLE + MODEL + ":generateContent", {"x-goog-api-key": key}, {
        "generationConfig": {"audioTranscriptionConfig": config},
        "contents": [{"parts": [{"inlineData": {"mimeType": "audio/flac", "data": audio}}]}]})


def router(audio, key, lang, terms, speakers):
    params = {"model": "google/" + MODEL, "response_format": "verbose_json",
              "timestamp_granularities": ["word"], "diarize": speakers,
              "input_audio": {"data": audio, "format": "flac"}}
    if terms:
        params["keyterms"] = terms
    if lang:
        params["language"] = lang.split("-")[0].lower()
    return post(ROUTER, {"Authorization": "Bearer " + key}, params)


def offset(value):
    if isinstance(value, str):
        value = value.removesuffix("s")
    value = float(value)
    if not math.isfinite(value) or value < 0:
        raise TranscriptionError("invalid timing")
    return value


def join_text(parts):
    result = ""
    for piece in parts:
        if result and piece and re.match(r"[A-Za-z0-9]", piece) and result[-1].isascii() and result[-1].isalnum():
            result += " "
        result += piece
    return result.strip()


def unpack(provider, raw, speakers, duration):
    groups = []
    if provider == "google":
        candidate = raw["candidates"][0]
        if candidate.get("finishReason") != "STOP":
            raise TranscriptionError("incomplete Google result")
        for part in candidate["content"]["parts"]:
            block = part["audioTranscription"]
            groups.append((block.get("text", ""), block.get("languageCode"), block.get("speakerLabel"),
                           [(w["word"], w.get("startOffset", 0), w["endOffset"]) for w in block.get("words", [])]))
        full_text = join_text([g[0] for g in groups])
    else:
        full_text = raw["text"]
        for word in raw.get("words", []):
            speaker = word.get("speaker_label", word.get("speaker"))
            if (not groups or groups[-1][2] != speaker
                    or groups[-1][3][-1][0].rstrip().endswith((".", "!", "?", "。", "！", "？"))):
                groups.append(("", raw.get("language"), speaker, []))
            groups[-1][3].append((word["word"], word["start"], word["end"]))
    segments, words, languages = [], [], []
    for phrase, language, speaker, items in groups:
        if not items:
            if phrase.strip():
                raise TranscriptionError("missing word timestamps")
            continue
        if speakers and (speaker is None or speaker == ""):
            raise TranscriptionError("missing speaker labels")
        first = len(words)
        for token, start, end in items:
            start, end = offset(start), offset(end)
            if (not isinstance(token, str) or not token.strip() or end < start or end > duration + .15
                    or (words and start < words[-1]["start"])):
                raise TranscriptionError("invalid word alignment")
            words.append({"w": token, "start": start, "end": end})
        segments.append({"speaker": speaker, "start": words[first]["start"],
                         "end": max(w["end"] for w in words[first:]),
                         "text": phrase or join_text([w[0] for w in items])})
        if language:
            languages.append(language)
    if bool(full_text.strip()) != bool(words):
        raise TranscriptionError("incomplete transcript")
    # A verbose response can contain a full transcript with a truncated alignment.
    # Compare lexical content, ignoring spacing and punctuation between Chinese/English words.
    def lexical(text):
        return "".join(c for c in text.casefold() if c.isalnum())

    if lexical(full_text) != lexical("".join(w["w"] for w in words)):
        raise TranscriptionError("word alignment does not cover transcript")
    return full_text.strip(), languages, segments, words


def record(entry):
    entry["utc"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    with USAGE.open("a", encoding="utf-8") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.write(json.dumps(entry, separators=(",", ":")) + "\n")
        stream.flush()


def recognize(chunk, duration, options, terms):
    audio = base64.b64encode(chunk.read_bytes()).decode("ascii")
    routes = [("google", google, os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")),
              ("openrouter", router, os.getenv("OPENROUTER_API_KEY"))]
    errors = []
    for name, call, key in routes:
        entry = {"provider": name, "model": MODEL, "audio_seconds": duration,
                 "submitted_seconds": 0, "estimated_usd": None, "cost_basis": "unknown"}
        started = time.monotonic()
        try:
            if not key:
                raise TranscriptionError("unconfigured")
            entry["submitted_seconds"] = duration
            raw = call(audio, key, options.lang, terms, options.speakers)
            usage = raw.get("usageMetadata", {}) if name == "google" else raw.get("usage", {})
            if name == "google":
                inp, out = usage.get("promptTokenCount"), usage.get("candidatesTokenCount")
                entry.update(input_tokens=inp, output_tokens=out,
                             cost_basis="standard_token_rate" if inp is not None and out is not None else "duration_estimate")
                entry["estimated_usd"] = ((inp * 1.25 + out * 7.5) / 1e6
                                          if inp is not None and out is not None else duration / 60 * .0032)
            else:
                entry.update(input_tokens=usage.get("input_tokens"), output_tokens=usage.get("output_tokens"),
                             estimated_usd=usage.get("cost"), cost_basis="provider" if "cost" in usage else "unknown")
            result = unpack(name, raw, options.speakers, duration)
            entry["status"] = "ok"
            return result
        except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            reason = (f"HTTP {exc.code}" if isinstance(exc, error.HTTPError)
                      else str(exc) if isinstance(exc, TranscriptionError) else type(exc).__name__)
            entry["status"] = reason
            if not key:
                entry.update(estimated_usd=0, cost_basis="not_sent")
            errors.append(f"{name}: {reason}")
        finally:
            entry["elapsed_s"] = round(time.monotonic() - started, 3)
            record(entry)
    raise TranscriptionError(", ".join(errors))


def transcribe(source, options, directory):
    terms = vocabulary(options.vocab)
    if urlsplit(source).scheme.lower() in {"http", "https"}:
        with request.urlopen(source, timeout=60) as response, (directory / "source").open("wb") as output:
            shutil.copyfileobj(response, output)
        source = directory / "source"
    source = Path(source).resolve(strict=True)
    # Restrict the demuxers to self-contained media even when a URL supplies the bytes.
    media = ["-protocol_whitelist", "file", "-format_whitelist",
             "mov,matroska,webm,mp3,ogg,wav,flac,aac,ac3,mpeg,mpegts,avi,flv,amr,aiff,asf,au,caf"]
    probe = subprocess.check_output(["ffprobe", "-v", "error", *media, "-select_streams", "a:0",
                                     "-show_entries", "stream=duration:format=duration",
                                     "-of", "json", str(source)], timeout=60)
    info = json.loads(probe)
    if not info["streams"]:
        raise TranscriptionError("media contains no audio track")
    duration = float(info["streams"][0].get("duration") or info["format"].get("duration", 0))
    limit = 900 if options.speakers else 8 * 3600
    if not 0 < duration <= limit:
        raise TranscriptionError(f"audio duration must be within {limit} seconds")
    # Lossless chunks have no codec priming delay. Keep at most one decoded clip on disk.
    span = 900 if options.speakers else 600
    lines, langs, segments, words = [], [], [], []
    chunk = directory / "audio.flac"
    for delta in range(0, math.ceil(duration), span):
        length = min(span, duration - delta)
        subprocess.run(["ffmpeg", "-nostdin", "-y", "-v", "error", *media, "-ss", str(delta),
                        "-i", str(source), "-t", str(length), "-map", "0:a:0", "-vn", "-ac", "1",
                        "-ar", "16000", "-c:a", "flac", str(chunk)], check=True, timeout=300)
        phrase, languages, segs, tokens = recognize(chunk, length, options, terms)
        for item in segs + tokens:
            for side in ("start", "end"):
                item[side] = round(min(delta + length, item[side] + delta), 4)
        lines.append(phrase)
        langs.extend(languages)
        segments.extend(segs)
        words.extend(tokens)
    return {"text": join_text(lines), "language": next(iter(langs), options.lang),
            "segments": segments, "words": words}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--speakers", action="store_true")
    parser.add_argument("--vocab", default=VOCAB)
    parser.add_argument("--lang", metavar="BCP-47")
    options = parser.parse_args()
    try:
        # Fail before submitting any billable audio if accounting cannot be opened.
        with USAGE.open("a", encoding="utf-8"):
            pass
        with tempfile.TemporaryDirectory(prefix="gtranscribe-") as tmp:
            try:
                result = transcribe(options.source, options, Path(tmp))
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                record({"provider": "cli", "model": MODEL, "status": "failed:" + type(exc).__name__,
                        "submitted_seconds": 0, "estimated_usd": 0, "cost_basis": "local"})
                raise
        print(json.dumps(result, ensure_ascii=False) if options.json else result["text"])
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print("gtranscribe:", str(exc) if isinstance(exc, TranscriptionError) else type(exc).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
