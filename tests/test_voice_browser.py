"""Call input, per-turn language selection, playback, and microphone cleanup."""
import json
import unittest

import test_contents_browser as fixtures


MICROPHONE = """window.voiceProbe = {level:0, tracks:[], native:[], deny:false, defer:false};
  class TestAudioContext {
    constructor(){this.state='running';this.sampleRate=48000;}
    resume(){this.state='running';return Promise.resolve();}
    close(){this.state='closed';return Promise.resolve();}
    createAnalyser(){return {fftSize:1024,getFloatTimeDomainData:values=>values.fill(voiceProbe.level)};}
    createMediaStreamSource(){return {connect(){}};}
    createBuffer(){return {};}
    createBufferSource(){return {connect(){},start(){setTimeout(()=>this.onended?.(),15);},stop(){this.onended?.();}};}
    decodeAudioData(data,ok){const clip={duration:.1};ok?.(clip);return Promise.resolve(clip);}
  }
  window.AudioContext=window.webkitAudioContext=TestAudioContext;
  Object.defineProperty(navigator.mediaDevices,'getUserMedia',{configurable:true,value:async () => {
    if(voiceProbe.deny) throw new DOMException('Blocked','NotAllowedError');
    const track={readyState:'live',stop(){this.readyState='ended';}};voiceProbe.tracks.push(track);
    const stream={getTracks:()=>[track],getAudioTracks:()=>[track]};
    if(voiceProbe.defer) return await new Promise(resolve=>{voiceProbe.resolve=()=>resolve(stream);});
    return stream;
  }});
  window.MediaRecorder=class {
    static isTypeSupported(){return true;}
    constructor(stream,opts){this.state='inactive';this.mimeType=opts?.mimeType||'audio/webm';}
    start(){this.state='recording';}
    stop(){this.state='inactive';queueMicrotask(()=>{
      this.ondataavailable?.({data:new Blob(['recorded question'],{type:this.mimeType})});this.onstop?.();
    });}
  };
  window.SpeechRecognition=window.webkitSpeechRecognition=class {
    constructor(){voiceProbe.native.push(this);}
    start(){this.onstart?.(); if(voiceProbe.network) queueMicrotask(()=>this.onerror?.({error:'network'}));}
    abort(){this.onend?.();}
  };
"""


@unittest.skipUnless(fixtures.HAS_PLAYWRIGHT, "Playwright is an optional browser-test dependency")
class VoiceBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = fixtures.ContentsBrowserTests
        cls.fixture.setUpClass()

    @classmethod
    def tearDownClass(cls):
        cls.fixture.tearDownClass()

    def setUp(self):
        self.case = self.fixture()
        self.case.setUp()
        self.page, self.context = self.case.page, self.case.context
        self.chat, self.recordings, self.spoken = [], [], []
        self.turn = ("en", "What does this finding mean?", "The study found a clear result.")
        self.context.route("**/api/config", lambda route: route.fulfill(json={"voices":["af_heart","am_michael"],"voice":"af_heart","tts_ok":True,"ai_ok":True}))
        def tts(route):
            self.spoken.append(route.request.post_data_json)
            route.fulfill(body=fixtures.silent_wav(),content_type="audio/wav")
        self.context.route("**/api/tts", tts)
        self.context.route("**/api/speech/prepare", lambda route: route.fulfill(json={"ok":True}))
        def transcribe(route):
            self.recordings.append(route.request.post_data_buffer)
            route.fulfill(json={"text":self.turn[1], "language":self.turn[0]})
        self.context.route("**/api/speech/transcribe", transcribe)
        def answer(route):
            self.chat.append(route.request.post_data_json)
            route.fulfill(body='data: '+json.dumps({"t":self.turn[2]})+'\n\ndata: [DONE]\n\n',
                          content_type="text/event-stream", headers={"Content-Language":self.turn[0]})
        self.context.route("**/api/chat", answer)

    def tearDown(self):
        self.page.evaluate("if(typeof stopEverything==='function')stopEverything();else stopAll();")
        self.case.tearDown()

    def open_call(self, mobile=False, native="network"):
        self.mobile = mobile
        self.context.add_init_script(MICROPHONE + ("window.SpeechRecognition=window.webkitSpeechRecognition=undefined;" if native == "none" else ""))
        self.page.goto(self.fixture.url+('/m' if mobile else '/'),wait_until="domcontentloaded")
        self.page.locator('#libList button' if mobile else '#recentList .open').first.wait_for()
        self.page.evaluate("id=>openDoc(id)",fixtures.ARTICLE)
        self.page.evaluate("network=>{voiceProbe.network=network;}", native == "network")
        self.call = self.page.locator('#callBtn' if mobile else '#talk')
        self.status = self.page.locator('#state' if mobile else '#callText')

    def speak(self):
        self.page.evaluate("voiceProbe.level=.2")
        self.page.wait_for_function("document.querySelector('#callText,#state').textContent.includes('Hearing you')")
        self.page.evaluate("voiceProbe.level=0")

    def test_call_uses_automatic_input_even_with_browser_recognition_installed(self):
        for mobile in (False,True):
            with self.subTest(mobile=mobile):
                self.open_call(mobile)
                self.call.click()
                self.page.wait_for_function("localVoice.active && document.querySelector('#callText,#state').textContent.includes('Listening')")
                self.speak()
                self.page.wait_for_function("S.chat.some(m=>m.role==='assistant'&&m.text==='The study found a clear result.')")
                self.assertEqual(self.chat[-1]["message"],"What does this finding mean?")
                self.assertEqual(self.chat[-1]["language"],"en")
                self.assertIn(b"recorded question",self.recordings[-1])
                self.assertNotIn(b'name="language"', self.recordings[-1])
                self.assertEqual(self.page.evaluate("voiceProbe.native.length"), 0)
                self.page.evaluate("if(typeof stopEverything==='function')stopEverything();else stopAll();")
                self.assertTrue(self.page.evaluate("voiceProbe.tracks.every(t=>t.readyState==='ended')"))

    def test_a_saved_english_preference_does_not_override_chinese_speech(self):
        self.open_call(native="none")
        self.page.evaluate("localStorage.setItem('ra.lang','en-US')")
        self.turn = ("zh","请解释这篇论文的结论。","这项研究比较了两种方法。")
        self.page.reload(wait_until="domcontentloaded")
        self.page.locator('#recentList .open').first.wait_for()
        self.page.evaluate("id=>openDoc(id)",fixtures.ARTICLE)
        self.call.click()
        self.page.wait_for_function("localVoice.active && document.querySelector('#callText').textContent==='Listening'")
        self.speak()
        self.page.wait_for_function("S.chat.some(m=>m.role==='assistant'&&m.text==='这项研究比较了两种方法。') && S.mode==='listening'")
        self.assertEqual(self.chat[0]["message"],"请解释这篇论文的结论。")
        self.assertEqual([(r["language"],r["text"]) for r in self.spoken],[("zh",self.turn[2])])

    def test_microphone_permission_failure_is_visible_and_can_be_retried(self):
        self.open_call(native="none")
        self.page.evaluate("voiceProbe.deny=true")
        self.call.click()
        self.page.wait_for_function("S.mode==='idle' && document.querySelector('#live').textContent.includes('Microphone access is blocked')")
        self.assertFalse(self.page.evaluate("localVoice.active"))
        self.assertEqual(self.chat,[])
        self.page.evaluate("voiceProbe.deny=false")
        self.call.click()
        self.page.wait_for_function("localVoice.active && document.querySelector('#callText').textContent==='Listening'")

    def test_device_fallback_only_uses_a_voice_in_the_reply_language(self):
        self.open_call()
        self.context.route("**/api/tts", lambda route: route.fulfill(status=422,json={"detail":"No server voice"}))
        self.page.evaluate("""() => {
          window.spokenOnDevice = [];
          window.SpeechSynthesisUtterance = class { constructor(text){this.text=text;} };
          Object.defineProperty(window,'speechSynthesis',{configurable:true,value:{
            getVoices:() => [{lang:'en-US',localService:true},{lang:'fr-CA',localService:true}],
            cancel(){}, speak(u){ spokenOnDevice.push([u.text,u.voice.lang]); setTimeout(()=>u.onend?.(),1); },
          }});
        }""")
        self.turn = ("fr","Que signifie ce résultat ?","Les deux groupes ont progressé.")
        self.call.click()
        self.page.evaluate("args=>userSaid(...args)",[self.turn[1],self.turn[0]])
        self.page.wait_for_function("spokenOnDevice.length === 1 && S.mode==='listening'")
        self.assertEqual(self.page.evaluate("spokenOnDevice"),[[self.turn[2],"fr-CA"]])

        self.turn = ("br","Petra eo ar respont?","Setu ar respont.")
        self.page.evaluate("args=>userSaid(...args)",[self.turn[1],self.turn[0]])
        self.page.get_by_role("status").filter(has_text="Couldn’t play the reply in Breton").wait_for()
        self.assertEqual(self.page.evaluate("spokenOnDevice.length"),1)
        self.assertEqual(self.page.locator(".msg.assistant .body").last.inner_text(),self.turn[2])

    def test_spoken_clips_and_device_fallback_follow_answer_even_when_question_is_english(self):
        sentences = ["这项研究比较了两种方法。","第二组记住了更多单词。"]
        answer = "".join(sentences)
        packets = [{"t":"这项研究","speech":[]},
                   {"t":sentences[0][4:],"speech":[{"text":sentences[0],"language":"zh"}]},
                   {"t":sentences[1],"speech":[{"text":sentences[1],"language":"zh"}]}]
        def respond(route):
            self.chat.append(route.request.post_data_json)
            route.fulfill(headers={"Content-Language":"en"},content_type="text/event-stream",
                          body="".join("data: "+json.dumps(p)+"\n\n" for p in packets)+"data: [DONE]\n\n")
        self.context.route("**/api/chat", respond)
        for mobile in (False, True):
            with self.subTest(mobile=mobile):
                self.open_call(mobile)
                self.spoken.clear()
                if not mobile:
                    self.page.locator("#voice").select_option("am_michael")
                self.assertEqual(self.page.locator("#voice").input_value(), "am_michael")
                if mobile:
                    self.page.evaluate("""() => {
                      window.deviceReads = [];
                      window.SpeechSynthesisUtterance = class {constructor(text){this.text=text;}};
                      Object.defineProperty(window,'speechSynthesis',{configurable:true,value:{
                        getVoices:()=>[{lang:'en-US',name:'Michael',localService:true},
                                       {lang:'zh-CN',name:'Tingting',localService:true},
                                       {lang:'zh-CN',name:'Yunxi',localService:true}],
                        cancel(){}, speak(u){deviceReads.push([u.text,u.voice.lang,u.voice.name]);setTimeout(()=>u.onend?.(),1);}
                      }});
                    }""")
                    def unavailable(route):
                        self.spoken.append(route.request.post_data_json)
                        route.fulfill(status=503, json={"detail":"Audio unavailable"})
                    self.context.route("**/api/tts", unavailable)
                self.call.click()
                self.page.wait_for_function("document.querySelector('#callText,#state').textContent==='Listening'")
                if mobile:
                    self.turn = ("en","Explain the results in Chinese.",answer)
                    self.speak()
                else:
                    self.page.locator("#input").fill("Explain the results in Chinese.")
                    self.page.locator("#send").click()
                self.page.wait_for_function("a=>S.chat.some(m=>m.role==='assistant'&&m.text===a)&&S.mode==='listening'",arg=answer)
                self.assertEqual([(r["text"],r["language"],r["voice"]) for r in self.spoken],[(s,"zh","am_michael") for s in sentences])
                if mobile:
                    self.assertEqual(self.page.evaluate("deviceReads"), [[s,"zh-CN","Yunxi"] for s in sentences])
                self.page.evaluate("if(typeof stopEverything==='function')stopEverything();else stopAll();")

    def test_hanging_up_before_permission_resolves_releases_the_late_stream(self):
        self.open_call(native="none")
        self.page.evaluate("voiceProbe.defer=true")
        self.call.click()
        self.page.wait_for_function("typeof voiceProbe.resolve==='function'")
        self.call.click()
        self.page.evaluate("voiceProbe.resolve()")
        self.page.wait_for_function("voiceProbe.tracks.every(t=>t.readyState==='ended')")
        self.assertFalse(self.page.evaluate("localVoice.active"))
        self.assertEqual(self.chat,[])

    def test_transcription_service_failure_does_not_leave_a_fake_listening_state(self):
        self.open_call(native="none")
        self.context.route("**/api/speech/prepare",lambda route:route.fulfill(status=503,json={"detail":"Voice recognition could not start."}))
        self.call.click()
        self.page.wait_for_function("S.mode==='idle' && document.querySelector('#live').textContent.includes('could not start')")
        self.assertTrue(self.page.evaluate("voiceProbe.tracks.every(t=>t.readyState==='ended')"))

    def test_first_question_is_kept_while_the_recognizer_warms_up(self):
        self.open_call()
        pending = []
        self.context.route("**/api/speech/prepare", lambda route: pending.append(route))
        self.turn = ("de","Was bedeutet das Ergebnis?","Der Abstand half beim Lernen.")
        self.call.click()
        self.page.wait_for_function("document.querySelector('#callText').textContent==='Listening'")
        self.speak()
        self.page.wait_for_function("document.querySelector('#callText').textContent.includes('Recognizing')")
        self.assertEqual(self.recordings, [])
        pending[0].fulfill(json={"ok":True})
        self.page.wait_for_function("text=>S.chat.some(m=>m.role==='assistant'&&m.text===text)",arg=self.turn[2])
        self.assertEqual(self.chat[-1]["language"], "de")

    def test_a_recorded_ai_echo_is_ignored_even_after_the_reply_finishes(self):
        self.open_call(native="none")
        self.context.route("**/api/speech/transcribe",lambda route:route.fulfill(json={"text":"The study found a clear result."}))
        self.call.click()
        self.page.wait_for_function("document.querySelector('#callText').textContent==='Listening'")
        self.page.evaluate("aiSaying='The study found a clear result.';setMode('speaking');voiceProbe.level=.2;")
        self.page.wait_for_timeout(250)  # an audible clip captured while the AI is speaking
        with self.page.expect_response("**/api/speech/transcribe"):
            self.page.evaluate("voiceProbe.level=0;aiSaying='';setMode('listening');")
        self.page.wait_for_function("document.querySelector('#callText').textContent==='Listening'")
        self.assertEqual(self.chat,[])

    def test_switching_languages_mid_call_changes_both_answer_and_spoken_audio(self):
        for mobile in (False,True):
            with self.subTest(mobile=mobile):
                self.open_call(mobile,native="ok")
                self.call.click()
                for self.turn in (("es","¿Cómo funciona?","Se compararon dos grupos."),
                                  ("ja","どのような結果でしたか。","最初のグループの成績が高かった。"),
                                  ("ar","ما هي النتيجة؟","حققت المجموعة الأولى نتائج أعلى.")):
                    self.page.wait_for_function("localVoice.active && document.querySelector('#callText,#state').textContent==='Listening'")
                    self.speak()
                    self.page.wait_for_function("answer=>S.chat.some(m=>m.role==='assistant'&&m.text===answer) && S.mode==='listening'",arg=self.turn[2])
                    self.assertEqual((self.chat[-1]["language"],self.chat[-1]["message"]),self.turn[:2])
                    self.assertEqual((self.spoken[-1]["language"],self.spoken[-1]["text"]),(self.turn[0],self.turn[2]))
                self.page.evaluate("if(typeof stopEverything==='function')stopEverything();else stopAll();")


if __name__ == "__main__":
    unittest.main()
