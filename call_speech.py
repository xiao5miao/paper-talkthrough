"""Choose a local speaking voice in the language of a call turn."""
import ctypes
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unicodedata
import wave
from functools import lru_cache
from pathlib import Path

import numpy as np
import regex
from fastapi import HTTPException
from langcodes import Language


def language_tag(value):
    tag = (value or "").lower().replace("_", "-")
    if not tag or tag == "auto":
        return ""
    if not re.fullmatch(r"[a-z]{2,3}(?:-[a-z0-9]{2,8})*", tag):
        raise HTTPException(422, "Invalid language tag.")
    try:
        Language.get(tag)
    except ValueError:
        raise HTTPException(422, "Invalid language tag.")
    # Whisper, the Apple voice catalog, and BCP 47 use different aliases.
    if tag in ("zh-hk", "zh-hant-hk", "zh-yue") or tag.startswith("yue-"):
        return "yue"
    base, separator, region = tag.partition("-")
    return {"jw": "jv", "tl": "fil", "cmn": "zh", "no": "nb"}.get(base, base) + separator + region


@lru_cache(maxsize=128)
def _script_letters(script):
    scripts = {"Jpan": ("Hira", "Kana", "Han"), "Kore": ("Hang", "Han"),
               "Hans": ("Han",), "Hant": ("Han", "Bopo")}.get(script, (script,))
    try:
        return regex.compile("|".join(fr"\p{{scx={code}}}" for code in scripts))
    except regex.error:
        return None


def _matches_script(letters, tag):
    script = Language.get(tag).maximize().script
    pattern = _script_letters(script)
    return bool(pattern and len(pattern.findall(letters)) * 2 >= len(letters))


def text_language(text, hint=None):
    """Choose a voice for the words being spoken. Keep the hint for ambiguous fragments."""
    from py3langid import rank

    hint = language_tag(hint)
    if hint in ("und", "zxx"):
        hint = ""
    base = hint.split("-")[0]
    letters = "".join(c for c in unicodedata.normalize("NFKC", text) if c.isalpha())
    if not letters:
        return hint or "en"

    names = [unicodedata.name(c, "") for c in letters]
    kana = sum(name.startswith(("HIRAGANA", "KATAKANA")) for name in names)
    hangul = sum(name.startswith("HANGUL") for name in names)
    han = sum(name.startswith("CJK ") for name in names)
    if kana or hangul:
        detected = "ja" if kana >= hangul else "ko"
        return hint if base == detected else detected
    if han:
        if base in ("zh", "yue"):
            return hint
        if base in ("ja", "ko"):
            # Short kanji/hanja labels cannot be disambiguated from their characters alone.
            best, second = rank(text)[:2]
            if han < 7 or best[0] in ("ja", "ko") or best[1] - second[1] < 3:
                return hint
        return "zh"

    ranking = rank(text)
    default = "en"
    if sum(n.startswith("LATIN ") for n in names) * 2 < len(letters):
        # A short Cyrillic, Arabic, or Indic reply can confuse the language classifier.
        # Select among voices for the writing system actually present in the reply.
        if hint and not _matches_script(letters, hint):
            hint = base = ""
        default = "und"
        compatible = []
        for entry in ranking:
            if _matches_script(letters, entry[0]):
                compatible.append(entry)
                if len(compatible) == 2:
                    break
        ranking = compatible
        if not ranking:
            return hint or "und"
    detected, best = ranking[0]
    second = ranking[1][1] if len(ranking) > 1 else float("-inf")
    if detected in ("und", "zxx") or best == second:
        return hint or default
    detected = language_tag(detected)
    if len(text.split()) <= 1 and letters.isascii() and best - second < 3:
        return hint or default
    if not hint or base == detected:
        return hint or detected
    # Names, acronyms and short fragments can fit several languages using the same script.
    if len(letters) <= 4 and letters.isascii():
        return hint
    if Language.get(detected).maximize().script == Language.get(hint).maximize().script:
        if len(letters) < 7 or best - second < 3:
            return hint
    return detected


_SENTENCE_END = re.compile(r"""(?:[.!?]+["”’')\]]*(?=\s)|[。！？؟।॥။።｡]+["”’')\]」』】]*)""")
_CLAUSE_END = re.compile(r"[,;:，；：،؛、—]")
_CJK_TERMS = regex.compile(r"([\p{Han}\p{Hiragana}\p{Katakana}\p{Hangul}]+)")
_TEXT_BREAK = re.compile(r"(?<=[。！？；：，、,;:!?\n])|(?<=\.)(?=\s)")


@lru_cache(maxsize=1)
def _simplifier():
    from opencc import OpenCC
    return OpenCC("t2s.json")


def simplified_chinese(text, language):
    if language and language.split("-")[0] in ("zh", "yue"):
        return _simplifier().convert(text)
    return text


class ReplyText:
    """Keep CJK clauses together for language detection and phrase-level script conversion."""
    def __init__(self, language):
        self.language = language
        self.pending = ""

    def push(self, delta="", *, final=False):
        if not self.pending and not _CJK_TERMS.search(delta):
            return delta
        clauses = _TEXT_BREAK.split(self.pending + delta)
        self.pending = "" if final else clauses.pop()
        result = []
        for clause in clauses:
            if _CJK_TERMS.search(clause):
                self.language = text_language(clause, self.language)
                clause = simplified_chinese(clause, self.language)
            result.append(clause)
        return "".join(result)


def _phrase_voices(phrase, hint):
    # A brief quoted name in e.g. an English explanation gets its own pronunciation.
    runs = _CJK_TERMS.split(phrase)
    if len(runs) > 1:
        surrounding = " ".join(runs[::2])
        words = re.findall(r"[^\W\d_]+", surrounding)
        if len(words) >= 5 and sum(map(len, words)) > 3 * sum(map(len, runs[1::2])):
            main = text_language(surrounding, hint)
            parts = []
            for i, run in enumerate(runs):
                run = run.strip()
                if not any(c.isalnum() for c in run):
                    if parts:
                        parts[-1]["text"] += run
                    continue
                parts.append({"text": run, "language": text_language(run, hint) if i % 2 else main})
            return main, parts
    main = text_language(phrase, hint)
    return main, [{"text": phrase, "language": main}]


class ReplySpeech:
    """Buffer streamed text only until a phrase can be pronounced in context."""
    def __init__(self, language):
        self.language = language
        self.pending = ""
        self.started = False

    def push(self, delta="", *, final=False):
        self.pending += delta
        parts = []
        while self.pending.strip():
            boundary = _SENTENCE_END.search(self.pending)
            if not boundary and not final:
                boundary = _CLAUSE_END.search(self.pending, 70 if self.started else 25)
            if not boundary and not final:
                break
            end = boundary.end() if boundary else len(self.pending)
            phrase = self.pending[:end].strip()
            self.pending = self.pending[end:].lstrip()
            if not any(c.isalnum() or unicodedata.category(c).startswith("S") for c in phrase):
                continue
            self.language, spoken = _phrase_voices(phrase, self.language)
            parts.extend(spoken)
            self.started = True
        return parts


def pcm_wav(pcm, sample_rate):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
        wav.writeframes(pcm)
    return buf.getvalue()


def to_wav(samples, sample_rate):
    pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2")
    return pcm_wav(pcm.tobytes(), sample_rate)


@lru_cache(maxsize=1)
def mandarin_g2p():
    from misaki.zh import ZHG2P
    return ZHG2P()  # IPA vocabulary used by the bundled Kokoro v1.0 model


_ENGLISH_TERMS = re.compile(r"([A-Za-z][A-Za-z0-9'’-]*(?:[ \t]+[A-Za-z][A-Za-z0-9'’-]*)*)")


def mandarin_phonemes(engine, text):
    pronunciations = []
    for index, part in enumerate(_ENGLISH_TERMS.split(text)):
        if not part.strip():
            continue
        if index % 2:  # English technical terms inside a Mandarin sentence
            pronunciations.append(engine.tokenizer.phonemize(part, lang="en-us"))
        else:
            pronunciations.append(mandarin_g2p()(part)[0])
    phonemes = " ".join(pronunciations).strip()
    if not phonemes or any(unicodedata.name(c, "").startswith("CJK ") for c in phonemes):
        return None
    return phonemes


# Non-English languages supported by the bundled Kokoro model and local phonemizers.
KOKORO_ESPEAK = {"es": "es", "fr": "fr-fr", "hi": "hi", "it": "it", "pt": "pt-br"}


@lru_cache(maxsize=len(KOKORO_ESPEAK))
def kokoro_g2p(language):
    from misaki.espeak import EspeakG2P
    return EspeakG2P(KOKORO_ESPEAK[language])


def voice_gender(voice):
    match = re.fullmatch(r"[a-z]([fm])_\w+", voice)
    return {"f": "female", "m": "male"}.get(match[1]) if match else None


@lru_cache(maxsize=1)
def mac_voices():
    # NSSpeechSynthesizer supplies both the exact name used by 'say' and its voice metadata.
    catalog = """ObjC.import('AppKit');
    JSON.stringify(ObjC.deepUnwrap($.NSSpeechSynthesizer.availableVoices).map(id => {
      const v = $.NSSpeechSynthesizer.attributesForVoice(id);
      return ['VoiceLocaleIdentifier','VoiceName','VoiceGender'].map(k => v.objectForKey(k).js);
    }));"""
    result = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", catalog],
                            capture_output=True, encoding="utf-8", timeout=8, check=True)
    # macOS lists the multilingual Eloquence voices as neutral in this metadata.
    profiles = {"Eddy": "male", "Grandpa": "male", "Reed": "male", "Rocko": "male",
                "Flo": "female", "Grandma": "female", "Sandy": "female", "Shelley": "female"}
    gender_names = {"VoiceGenderMale": "male", "VoiceGenderFemale": "female"}
    return [(language_tag(tag), name, gender_names.get(gender) or profiles.get(name.partition(" (")[0]))
            for tag, name, gender in json.loads(result.stdout) if tag and name]


def mac_audio(text, language, rate, gender):
    base = language.split("-")[0]
    candidates = [(tag, name) for tag, name, profile in mac_voices()
                  if tag.split("-")[0] == base and (not gender or profile == gender)]
    if not candidates:
        return None
    preferred = {"zh": "zh-cn", "fr": "fr-fr", "es": "es-es"}.get(language, language)
    _, voice = min(candidates, key=lambda item: (item[0] != preferred, "(" in item[1]))
    with tempfile.TemporaryDirectory() as directory:
        dest = Path(directory) / "reply.wav"
        subprocess.run(["/usr/bin/say", "-v", voice, "-r", str(rate), "-o", str(dest),
                        "--file-format=WAVE", "--data-format=LEI16@22050", "-f", "-"],
                       input=text.replace("[[", "["), encoding="utf-8", capture_output=True, timeout=30, check=True)
        return dest.read_bytes()


_AudioCallback = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.POINTER(ctypes.c_short), ctypes.c_int, ctypes.c_void_p)


@lru_cache(maxsize=1)
def espeak_library():
    from espeakng_loader import get_data_path, get_library_path
    lib = ctypes.CDLL(get_library_path())
    # Synchronous synthesis into a callback, with no sound device on the server.
    rate = lib.espeak_Initialize(2, 0, os.fsencode(get_data_path()), 0x8000)
    if rate <= 0:
        raise RuntimeError("Could not initialize eSpeak NG")
    lib.espeak_SetSynthCallback.argtypes = [_AudioCallback]
    lib.espeak_SetSynthCallback.restype = None
    lib.espeak_Synth.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint, ctypes.c_int,
                                 ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
    return lib, rate


def espeak_audio(text, language, rate, gender):
    # The server's speech queue grants exclusive access to the synthesizer.
    lib, sample_rate = espeak_library()
    base = language.split("-")[0]
    voice = {"zh": "cmn"}.get(base, base)
    variant = {"male": "+m3", "female": "+f3"}.get(gender, "")
    if all(lib.espeak_SetVoiceByName((tag + variant).encode()) for tag in dict.fromkeys((language, voice))):
        return None
    pcm = bytearray()

    @_AudioCallback
    def collect(samples, count, events):
        if samples and count > 0:
            pcm.extend(ctypes.string_at(samples, count * ctypes.sizeof(ctypes.c_short)))
        return 0

    lib.espeak_SetSynthCallback(collect)
    try:
        lib.espeak_SetParameter(1, rate, 0)  # words per minute
        encoded = text.encode("utf-8")
        if lib.espeak_Synth(encoded, len(encoded) + 1, 0, 1, 0, 1, None, None) or not pcm:
            return None
    finally:
        lib.espeak_SetSynthCallback(_AudioCallback())
    return pcm_wav(pcm, sample_rate)


@lru_cache(maxsize=2)
def mms_voice(iso3):
    """Download only the requested language. The files are reusable offline."""
    from huggingface_hub import hf_hub_download
    from huggingface_hub.errors import RemoteEntryNotFoundError
    import onnxruntime as ort

    repo = "willwade/mms-tts-multilingual-models-onnx"
    options = dict(revision="4f49fc254f11ddb0e35fbf25b6e48b04463a6779",
                   cache_dir=Path(__file__).parent / "models" / "mms", token=False)
    try:
        tokens = hf_hub_download(repo, f"{iso3}/tokens.txt", **options)
        model = hf_hub_download(repo, f"{iso3}/model.onnx", **options)
    except RemoteEntryNotFoundError:
        return None
    except Exception as error:
        raise HTTPException(503, "This voice needs a model download. Check the server connection and try again.") from error
    vocab = {}
    for line in Path(tokens).read_text(encoding="utf-8").splitlines():
        char, index = line.rsplit(" ", 1)  # a space is itself a speech token
        vocab[char] = int(index)
    settings = ort.SessionOptions()
    settings.intra_op_num_threads = 2
    session = ort.InferenceSession(model, sess_options=settings, providers=["CPUExecutionProvider"])
    return session, session.get_modelmeta().custom_metadata_map, vocab


def mms_audio(text, language, speed):
    from langcodes import Language, tag_is_valid
    if not tag_is_valid(language) or language in ("und", "zxx"):
        return None
    iso3 = Language.get(language).to_alpha3()
    voice = mms_voice({"fil": "tgl"}.get(iso3, iso3))
    if not voice:
        return None
    session, meta, vocab = voice
    samples = []
    # Bound memory use for long sentences, including text without word spaces.
    for part in re.findall(r".{1,220}(?:\s+|$)|.{1,220}", unicodedata.normalize("NFC", text.lower()), re.S):
        ids = [vocab[char] for char in part.strip() if char in vocab]
        if not ids:
            continue
        if meta.get("add_blank") == "1":
            with_blanks = [0] * (2 * len(ids) + 1)
            with_blanks[1::2] = ids
            ids = with_blanks
        audio, = session.run(["y"], {
            "x": np.array([ids], dtype=np.int64), "x_length": np.array([len(ids)], dtype=np.int64),
            "noise_scale": np.array([.667], dtype=np.float32), "length_scale": np.array([1 / speed], dtype=np.float32),
            "noise_scale_w": np.array([.8], dtype=np.float32),
        })
        samples.append(audio.ravel())
    return to_wav(np.concatenate(samples), int(meta["sample_rate"])) if samples else None


def multilingual_audio(text, language, speed, voice):
    rate = round(175 * speed)
    gender = voice_gender(voice)
    if sys.platform == "darwin":
        try:
            audio = mac_audio(text, language, rate, gender)
            if audio:
                return audio
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    try:
        audio = espeak_audio(text, language, rate, gender)
    except (ImportError, OSError, RuntimeError):
        audio = None
    if audio:
        return audio
    audio = mms_audio(text, language, speed)
    if audio:
        return audio
    raise HTTPException(422, f"No local voice is available on the server for {language}.")
