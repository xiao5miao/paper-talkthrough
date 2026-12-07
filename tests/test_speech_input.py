import io
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

import server
import speech_input


class SpeechInputTests(unittest.TestCase):
    def test_recording_is_transcribed_in_the_selected_language(self):
        model = Mock(supported_languages=["zh"])
        model.transcribe.return_value = (iter([SimpleNamespace(text=" 請解釋主要結論。 ")]), SimpleNamespace(duration=4, language="zh"))
        with patch.object(speech_input, "speech_model", return_value=model), TestClient(server.app) as client:
            response = client.post("/api/speech/transcribe", files={"file":("question.webm", b"recorded audio", "audio/webm")},
                                   data={"language":"zh-CN"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"text":"请解释主要结论。", "language":"zh"})
        args, options = model.transcribe.call_args
        self.assertIsInstance(args[0], io.BytesIO)
        self.assertEqual(options["language"], "zh")

    def test_language_is_detected_again_for_each_recording_and_preserved(self):
        model = Mock()
        with patch.object(speech_input, "speech_model", return_value=model), TestClient(server.app) as client:
            for language, question in (("ja","この國の結果を説明してください。"), ("es","¿Cuál es la conclusión?"),
                                       ("ar","ما هي النتائج؟"), ("fr","Que signifie ce résultat ?")):
                model.transcribe.return_value = ([SimpleNamespace(text=question)], SimpleNamespace(duration=4, language=language))
                res = client.post("/api/speech/transcribe", files={"file":("question", b"audio")})
                self.assertEqual(res.json(), {"text":question, "language":language})
                self.assertIsNone(model.transcribe.call_args.kwargs["language"])
                self.assertEqual(model.transcribe.call_args.kwargs["task"], "transcribe")

    def test_invalid_recordings_do_not_load_the_speech_model(self):
        with patch.object(speech_input, "speech_model") as load:
            for data, language, status in ((b"", "en-US", 400), (b"x"*(6*1024*1024+1), "en-US", 413), (b"audio", "invalid", 400)):
                with self.subTest(status=status, language=language):
                    with self.assertRaises(HTTPException) as result:
                        speech_input.transcribe_audio(data, language)
                    self.assertEqual(result.exception.status_code, status)
            load.assert_not_called()

    def test_silence_is_not_submitted_as_a_question(self):
        model = Mock()
        model.transcribe.return_value = (iter([]), SimpleNamespace(duration=3))
        with patch.object(speech_input, "speech_model", return_value=model):
            self.assertEqual(speech_input.transcribe_audio(b"audio"), {"text":"", "language":None})

    def test_decode_errors_and_long_recordings_have_clear_responses(self):
        model = Mock()
        with patch.object(speech_input, "speech_model", return_value=model):
            model.transcribe.side_effect = ValueError("decoder internals")
            with self.assertRaises(HTTPException) as result:
                speech_input.transcribe_audio(b"not audio")
            self.assertEqual(result.exception.status_code, 400)
            self.assertNotIn("decoder internals", result.exception.detail)
            model.transcribe.side_effect = None
            model.transcribe.return_value = (iter([]), SimpleNamespace(duration=60))
            with self.assertRaises(HTTPException) as result:
                speech_input.transcribe_audio(b"audio")
            self.assertEqual(result.exception.status_code, 413)

    def test_prepare_reports_model_initialization_failure(self):
        with patch.object(server, "speech_model", side_effect=HTTPException(503,"Voice recognition could not start.")), TestClient(server.app) as client:
            response = client.post("/api/speech/prepare")
        self.assertEqual(response.status_code, 503)
        self.assertIn("could not start", response.json()["detail"])


if __name__ == "__main__":
    unittest.main()
