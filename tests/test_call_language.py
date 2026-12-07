import io
import json
import unittest
import wave
from difflib import SequenceMatcher
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from fastapi.testclient import TestClient

import call_speech
import server
import speech_input


class CallLanguageTests(unittest.TestCase):
    def test_local_wav_reads_the_mandarin_words_when_the_question_was_english(self):
        weights = next((p for p in speech_input.MODEL_DIR.glob("models--Systran--faster-whisper-base/snapshots/*/model.bin")
                        if p.is_file()), None)
        if not weights or not all((server.MODEL_DIR / f).is_file() for f in ("kokoro-v1.0.onnx", "voices-v1.0.bin")):
            self.skipTest("This acoustic check uses locally installed Kokoro and Whisper weights.")
        from faster_whisper import WhisperModel
        from pypinyin import lazy_pinyin
        recognizer = WhisperModel(str(weights.parent), device="cpu", compute_type="int8", cpu_threads=4, local_files_only=True)
        line = "这项研究发现，分开练习可以帮助学生记住更多单词。"
        with TestClient(server.app) as client, patch.object(speech_input, "speech_model", return_value=recognizer):
            clip = client.post("/api/tts", json={"text":line, "language":"en", "voice":"am_michael"})
            self.assertEqual(clip.status_code, 200)
            transcript = speech_input.transcribe_audio(clip.content)
        self.assertEqual(transcript["language"], "zh")
        # Ignore punctuation and homophones when checking what was actually pronounced.
        sounds = lambda t: [s for s in lazy_pinyin(t) if s.isalpha()]
        self.assertGreater(SequenceMatcher(None, sounds(line), sounds(transcript["text"])).ratio(), .8, transcript)

    def test_english_question_with_chinese_answer_streams_chinese_speech(self):
        doc = {"title":"Paper", "sents":[{"t":"Spaced practice improved memory.", "g":0, "p":1}]}
        tokens = ["這項", "研究比較了兩種方法。", "第二句沒有句號"]
        chunks = [SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=t, tool_calls=[]))]) for t in tokens]
        with patch.object(server, "load_doc", return_value=doc), patch.object(server, "API_KEY", "test"), \
                patch.object(server, "open_stream", return_value=(chunks, False)), TestClient(server.app) as client:
            response = client.post("/api/chat", json={"doc_id":"sample","pos":0,"message":"Please explain in Chinese.","language":"en"})
        packets = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: {")]
        self.assertEqual("".join(p["t"] for p in packets), "这项研究比较了两种方法。第二句没有句号")
        self.assertEqual([part for p in packets for part in p["speech"]],
                         [{"text":"这项研究比较了两种方法。","language":"zh"},{"text":"第二句没有句号","language":"zh"}])

    def test_streamed_script_conversion_keeps_phrase_context_and_other_languages(self):
        for hint, pieces, expected in (
                ("zh", ["  乾", "坤與乾", "燥，\n", "記憶與 AI", "。"], "  乾坤与干燥，\n记忆与 AI。"),
                ("yue", ["好，繼", "續讀。"], "好，继续读。"),
                ("zh", ["日本", "語で説", "明します。", "結果。"], "日本語で説明します。結果。"),
                ("ja", ["國際", "會議"], "國際會議")):
            stream = call_speech.ReplyText(hint)
            self.assertEqual("".join(stream.push(piece) for piece in pieces) + stream.push(final=True), expected)
        self.assertEqual(call_speech.ReplyText("zh").push("Here is "), "Here is ")

    def test_chinese_tool_turn_uses_simplified_text_and_exact_document_coordinates(self):
        source = "記憶與練習相關。"
        doc = {"title":"Paper", "sents":[{"t":source, "g":0, "p":1}]}
        parameters = json.dumps({"quote":source, "note":"經常練習"}, ensure_ascii=False)
        tool = SimpleNamespace(index=0, id="note", function=SimpleNamespace(name="add_note", arguments=parameters))
        def chunk(content, calls):
            return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=content, tool_calls=calls))])
        rounds = [([chunk("我會幫你記下來", [tool])], True), ([chunk("已經記好了。", [])], True)]
        with patch.object(server, "load_doc", return_value=doc), patch.object(server, "API_KEY", "test"), \
                patch.object(server, "open_stream", side_effect=rounds) as opened, TestClient(server.app) as client:
            reply = client.post("/api/chat", json={"doc_id":"sample","message":"請加一個筆記。","pos":0})
        packets = [json.loads(line[6:]) for line in reply.text.splitlines() if line.startswith("data: {")]
        self.assertEqual("".join(p.get("t","") for p in packets), "我会帮你记下来 已经记好了。")
        self.assertEqual([s["text"] for p in packets for s in p.get("speech",[])], ["我会帮你记下来","已经记好了。"])
        action = next(p["action"] for p in packets if "action" in p)
        self.assertEqual((action["text"], action["o1"], action["o2"], action["note"]), (source,0,len(source),"经常练习"))
        self.assertIn({"status":"📝 已添加笔记：经常练习"}, packets)
        self.assertEqual(opened.call_args.args[0][-2]["content"], "我会帮你记下来")

    def test_language_follows_the_written_script_and_preserves_ambiguous_hints(self):
        for text, hint, expected in (
                ("好。","en","zh"), ("這是關於 working memory 的研究。","en","zh"), ("結果","ja","ja"),
                ("日本語で説明します。","en","ja"), ("主要 결과입니다.","en","ko"), ("呢個方法好有用。","yue","yue"),
                ("Les élèves ont retenu davantage de mots.","en","fr"), ("Участники запомнили больше слов.","en","ru"),
                ("هذا هو الاستنتاج الرئيسي للدراسة.","en","ar"), ("Paris","de","de"), ("2026","fr","fr")):
            with self.subTest(text=text):
                self.assertEqual(call_speech.text_language(text, hint), expected)
        parts = call_speech.ReplySpeech("en").push("The Chinese word 记忆 means memory in this passage.", final=True)
        self.assertEqual([p["language"] for p in parts], ["en","zh","en"])
        self.assertEqual(parts[1]["text"], "记忆")

    def test_wrong_or_missing_hint_does_not_send_han_to_the_english_phonemizer(self):
        model = Mock()
        model.get_voices.return_value = ["am_michael","af_heart","zf_xiaoxiao"]
        model.tokenizer.phonemize.return_value = "mɛməri"
        model.create.return_value = np.array([0, .1, -.1]), 24000
        g2p = Mock(return_value=("ʂɨ↘", None))
        with patch.object(server,"kokoro",return_value=model), patch.object(call_speech,"mandarin_g2p",return_value=g2p), \
                patch.object(server,"_tts_cache", server.OrderedDict()), TestClient(server.app) as client:
            for voice in ("am_michael", "af_heart"):
                for tag in ({"language":"en"}, {}, {"language":"zh"}):
                    reply = client.post("/api/tts",json={"text":"这是 memory 的意思。","voice":voice, **tag})
                    self.assertEqual(reply.status_code, 200)
                    self.assertEqual(reply.headers["Content-Language"], "zh")
                model.create.assert_called_once_with("ʂɨ↘ mɛməri ʂɨ↘", voice=voice, speed=1, is_phonemes=True)
                model.tokenizer.phonemize.assert_called_once_with("memory", lang="en-us")
                self.assertEqual([call.args[0] for call in g2p.call_args_list], ["这是 ", " 的意思。"])
                model.create.reset_mock()
                model.tokenizer.phonemize.reset_mock()
                g2p.reset_mock()

    def test_missing_mandarin_model_keeps_the_correct_language_on_system_fallback(self):
        with patch.object(server, "kokoro", side_effect=server.HTTPException(503, "Missing voice")), \
                patch.object(server,"multilingual_audio",return_value=b"local audio") as local:
            self.assertEqual(server.synthesize("今天早上。","zh","am_michael",1), b"local audio")
            local.assert_called_once_with("今天早上。","zh",1,"am_michael")

    def test_other_supported_languages_use_the_selected_kokoro_speaker(self):
        model = Mock()
        model.get_voices.return_value = ["am_michael"]
        model.create.return_value = np.zeros(20), 24000
        with patch.object(server, "kokoro", return_value=model), patch.object(server, "kokoro_g2p") as g2p:
            g2p.return_value.return_value = ("bɔ̃ʒˈuʁ", None)
            server.synthesize("Bonjour.", "fr", "am_michael", 1.2)
            model.create.assert_called_once_with("bɔ̃ʒˈuʁ", voice="am_michael", speed=1.2, is_phonemes=True)
            g2p.assert_called_once_with("fr")
            server.synthesize("Hello.", "en", "am_michael", 1)
            model.create.assert_called_with("Hello.", voice="am_michael", speed=1, lang="en-us")

    def test_current_question_controls_the_reply_even_with_english_context_and_history(self):
        doc = {"title":"An English paper", "sents":[{"t":"A study of two groups.", "g":0, "p":1}]}
        delta = SimpleNamespace(content="Réponse.", tool_calls=[])
        chunk = SimpleNamespace(choices=[SimpleNamespace(delta=delta)])
        with patch.object(server, "load_doc", return_value=doc), patch.object(server, "API_KEY", "test"), \
                patch.object(server, "open_stream", return_value=([chunk], False)) as opened, TestClient(server.app) as client:
            for code, question, expected in (("fr","Expliquez ce passage.","fr"), ("tl","Ano ang ibig sabihin nito?","fil"),
                                             (None,"¿Cuál es el resultado principal de este estudio?","es")):
                result = client.post("/api/chat", json={"doc_id":"sample","pos":0,"message":question,"language":code,
                                     "history":[{"role":"assistant","content":"This was the previous answer."}]})
                self.assertEqual(result.headers["Content-Language"], expected)
                messages, _, plain, _ = opened.call_args.args
                self.assertIn("language of the listener's current question", plain)
                self.assertIn("Simplified Chinese", plain)
                if code:
                    self.assertIn(f"this question is {expected} (BCP 47)", plain)
                    self.assertIn(f"this question is {expected} (BCP 47)", messages[0]["content"][1]["text"])
                self.assertEqual(messages[-1]["content"], question)

    def test_identical_text_is_cached_separately_for_each_voice_language(self):
        with patch.object(server, "multilingual_audio", side_effect=lambda text,lang,speed,voice: lang.encode()) as speak, \
                patch.object(server, "kokoro") as english, patch.object(server, "_tts_cache", server.OrderedDict()), \
                TestClient(server.app) as client:
            for lang in ("nl","de","nl"):
                reply = client.post("/api/tts", json={"text":"Paris","language":lang,"speed":1.1})
                self.assertEqual(reply.content, lang.encode())
            self.assertEqual(speak.call_count, 2)
            english.assert_not_called()

    def test_a_missing_local_voice_does_not_use_an_english_voice(self):
        with patch.object(call_speech, "mac_audio",return_value=None), patch.object(call_speech,"espeak_audio",return_value=None), \
                patch.object(call_speech, "mms_audio",return_value=None), patch.object(server,"kokoro") as english, TestClient(server.app) as client:
            response = client.post("/api/tts",json={"text":"Test reply","language":"br"})
            self.assertEqual(response.status_code,422)
            self.assertIn("br", response.json()["detail"])
            english.assert_not_called()

    def test_mms_uses_language_specific_tokens_and_only_the_waveform_output(self):
        model = Mock()
        model.run.return_value = [np.array([[[0,.25,-.25,0]]], dtype=np.float32)]
        fixture = model, {"add_blank":"1","sample_rate":"16000"}, {"a":3," ":2,"b":1}
        with patch.object(call_speech, "mms_voice", return_value=fixture) as load:
            audio = call_speech.mms_audio("A b!", "fil", 1.25)
        load.assert_called_once_with("tgl")
        outputs, inputs = model.run.call_args.args
        self.assertEqual(outputs, ["y"])
        self.assertEqual(inputs["x"].tolist(), [[0,3,0,2,0,1,0]])
        self.assertAlmostEqual(float(inputs["length_scale"][0]), .8, places=5)
        with wave.open(io.BytesIO(audio)) as wav:
            self.assertEqual((wav.getframerate(), wav.getnframes()), (16000, 4))
