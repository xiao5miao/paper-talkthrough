"""Browser regression checks for contents navigation and scrollspy.

Run with: python -m unittest discover -s tests -v
Requires Playwright and Chrome/Chromium; skipped when those dev tools are absent.
All documents and reading state are kept in a temporary library.
"""
import importlib.util
import io
import json
import re
import socket
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

import pymupdf
import uvicorn

import server
from test_pdf_figures import figure_pdf


HAS_PLAYWRIGHT = importlib.util.find_spec("playwright") is not None
ARTICLE = "0123456789abcdef"
PLAIN = "0123456789abcdee"
LONG = "0123456789abcded"
FIGURES = "0123456789abcdec"
TALL_FIGURE = "0123456789abcdeb"
RENAME = "0123456789abcde9"
PLAYBACK = "0123456789abcde8"
MULTIPART = "0123456789abcde7"


def playback_pdf(long=False):
    pdf = pymupdf.open()
    page = pdf.new_page(width=612, height=792)
    if long:
        text = "A long sentence " + "keeps its complete spoken text and page highlight aligned " * 35 + "."
        assert page.insert_textbox((72, 90, 540, 700), text, fontsize=11) >= 0
    else:
        page.insert_textbox((72, 110, 540, 225),
                            "The first sentence describes a distinctive amber observation. "
                            "The second sentence explains a different blue result.", fontsize=11)
        page.insert_text((72, 270), "Figure 1: This caption should be skipped during reading.", fontsize=10)
        page = pdf.new_page(width=612, height=792)
        page.insert_textbox((72, 110, 540, 225),
                            "The third sentence continues on a new page with a green finding. "
                            "The fourth sentence ends the reading sample with a violet conclusion.", fontsize=11)
    data = pdf.tobytes()
    pdf.close()
    return data


def silent_wav(seconds=.2):
    stream = io.BytesIO()
    with wave.open(stream, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(b"\0\0" * int(16000 * seconds))
    return stream.getvalue()


def make_article():
    pdf = pymupdf.open()
    body = "The evidence explains how the study was conducted and how the results were interpreted. " * 18
    for index, heading in enumerate(("1. Background", "2. Methods", "3. Findings")):
        page = pdf.new_page(width=612, height=792)
        if index == 0:
            page.insert_text((72, 65), "A Paper With Sections", fontsize=20)
        page.insert_text((72, 120), heading, fontsize=16, fontname="hebo")
        if index == 1:
            page.insert_text((72, 160), "2.1. Participants", fontsize=12, fontname="hebo")
        end = 380 if index == 2 else 710
        text = body[:500] if index == 2 else body
        assert page.insert_textbox((72, 195, 540, end), text, fontsize=11) >= 0
        if index == 2:
            page.insert_text((72, 450), "4. Conclusion", fontsize=16, fontname="hebo")
            page.insert_text((72, 480), "The final section is deliberately short.", fontsize=11)
    data = pdf.tobytes()
    pdf.close()
    return data


@unittest.skipUnless(HAS_PLAYWRIGHT, "Playwright is an optional browser-test dependency")
class ContentsBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.runtime = sync_playwright().start()
        candidates = [Path(cls.runtime.chromium.executable_path),
                      Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
                      Path("/usr/bin/chromium"), Path("/usr/bin/chromium-browser")]
        executable = next((path for path in candidates if path.exists()), None)
        if executable is None:
            cls.runtime.stop()
            raise unittest.SkipTest("Chrome/Chromium is required for browser checks")
        cls.folder = tempfile.TemporaryDirectory()
        cls.library = Path(cls.folder.name)
        cls.library_patch = patch.object(server, "LIB", cls.library)
        cls.library_patch.start()
        data = make_article()
        sentences, geometry = server.parse_pdf(data)
        cls.write_doc(ARTICLE, "Sectioned paper", sentences)
        (cls.library / f"{ARTICLE}.pdf").write_bytes(data)
        (cls.library / f"{ARTICLE}.geo.json").write_text(json.dumps(geometry))
        cls.write_doc(PLAIN, "Plain paper", [{"t":"An ordinary paragraph without section headings.","p":1,"g":0}])
        long = [{"t":"Long Paper", "p":1,"g":0,"h":1,"role":"title"}]
        for index in range(45):
            long.extend([{"t":f"Section {index + 1}","p":1,"g":index * 2 + 1,"h":2},
                         {"t":"A long section with enough content to scroll. " * 12,"p":1,"g":index * 2 + 2}])
        cls.write_doc(LONG, "Long paper", long)
        raster = pymupdf.open(stream=figure_pdf(), filetype="pdf")
        vector = pymupdf.open(stream=figure_pdf(kind="vector", caption="above"), filetype="pdf")
        raster.insert_pdf(vector)
        data = raster.tobytes(); raster.close(); vector.close()
        sentences, geometry = server.parse_pdf(data)
        cls.write_doc(FIGURES, "Paper with figures", sentences, geometry["figures"])
        (cls.library / f"{FIGURES}.pdf").write_bytes(data)
        (cls.library / f"{FIGURES}.geo.json").write_text(json.dumps(geometry))
        data = figure_pdf(rotation=90)
        sentences, geometry = server.parse_pdf(data)
        cls.write_doc(TALL_FIGURE, "Tall figure", sentences, geometry["figures"])
        (cls.library / f"{TALL_FIGURE}.pdf").write_bytes(data)
        (cls.library / f"{TALL_FIGURE}.geo.json").write_text(json.dumps(geometry))
        rename_sents = json.loads((cls.library / f"{ARTICLE}.json").read_text())["sents"]
        cls.write_doc(RENAME, "Rename sample", rename_sents)
        (cls.library / f"{RENAME}.state.json").write_text(json.dumps({
            "v":server.PARSER_VERSION,"pos":3,
            "hls":[{"id":"saved-note","s1":3,"s2":3,"o1":0,"o2":10,"c":2,"note":"Keep this note","text":rename_sents[3]["t"][:10]}],
            "chat":[{"role":"user","text":"Keep this conversation","a":3}],
        }))
        for doc_id, long in ((PLAYBACK, False), (MULTIPART, True)):
            data = playback_pdf(long=long)
            sents, geo = server.parse_pdf(data)
            cls.write_doc(doc_id, "Playback sample", sents)
            (cls.library / f"{doc_id}.pdf").write_bytes(data)
            (cls.library / f"{doc_id}.geo.json").write_text(json.dumps(geo))
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        cls.url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        cls.http = uvicorn.Server(uvicorn.Config(server.app, log_level="error", lifespan="off"))
        cls.thread = threading.Thread(target=cls.http.run, kwargs={"sockets":[sock]}, daemon=True)
        cls.thread.start()
        deadline = time.monotonic() + 5
        while not cls.http.started and time.monotonic() < deadline:
            time.sleep(.02)
        if not cls.http.started:
            raise RuntimeError("Temporary test server failed to start")
        cls.browser = cls.runtime.chromium.launch(executable_path=str(executable), headless=True)

    @classmethod
    def write_doc(cls, doc_id, title, sents, figures=None):
        (cls.library / f"{doc_id}.json").write_text(json.dumps({"id":doc_id,"title":title,"v":server.PARSER_VERSION,"sents":sents,"figures":figures or []}))

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.http.should_exit = True
        cls.thread.join(timeout=5)
        cls.runtime.stop()
        cls.library_patch.stop()
        cls.folder.cleanup()

    def setUp(self):
        server.rename_doc(RENAME, server.RenameDocReq(title="Rename sample"))
        for doc_id in (PLAYBACK, MULTIPART):
            (self.library / f"{doc_id}.state.json").unlink(missing_ok=True)
        self.context = self.browser.new_context(viewport={"width":1440,"height":1000}, reduced_motion="reduce")
        # Keepalive saves on context shutdown can outlive request routing.
        self.context.add_init_script("addEventListener('pagehide', event => event.stopImmediatePropagation(), {capture:true})")
        self.context.route("https://fonts.googleapis.com/**", lambda route: route.abort())
        self.context.route("https://fonts.gstatic.com/**", lambda route: route.abort())
        self.context.route("**/api/config", lambda route: route.fulfill(json={"voices":["af_heart"],"voice":"af_heart","tts_ok":True,"ai_ok":False}))
        # Inspect navigation without writing reading state, even in the test library.
        self.context.route("**/api/state/**", lambda route: route.fulfill(json={"ok":True}))
        self.tts_requests = []
        def block_tts(route):
            self.tts_requests.append(route.request.url)
            route.fulfill(status=503, body="Speech is disabled in navigation tests")
        self.context.route("**/api/tts", block_tts)
        self.page = self.context.new_page()
        self.page.set_default_timeout(8000)
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))

    def tearDown(self):
        self.context.close()
        self.assertEqual(self.errors, [])

    def open_article(self, doc_id=ARTICLE, mobile=False):
        self.page.goto(self.url + ("/m" if mobile else "/"), wait_until="domcontentloaded")
        self.page.locator("#libList button" if mobile else "#recentList .open").first.wait_for()
        self.page.evaluate("id => openDoc(id)", doc_id)
        self.page.wait_for_function("document.querySelectorAll('.toc-link[aria-current]').length === 1")

    def active(self):
        return self.page.locator('.toc-link[aria-current="location"]')

    def scroll_to_heading(self, text, mobile=False):
        self.page.locator("#text .doc-heading").filter(has_text=text).first.evaluate("""(heading, mobile) => {
          const root = document.querySelector(mobile ? '#text' : '#reader');
          const offset = mobile ? document.querySelector('#topbar').offsetHeight + 24 : 72;
          root.scrollTop += heading.getBoundingClientRect().top - root.getBoundingClientRect().top - offset + 2;
        }""", mobile)
        self.page.wait_for_function("label => document.querySelector('.toc-link[aria-current]')?.textContent === label", arg=text)

    def open_playback(self, doc_id=PLAYBACK, controlled=True):
        if controlled:
            # Control buffering, playback, failures and late promises without
            # depending on the machine's sound device or wall-clock timing.
            self.page.add_init_script("""window.audioProbe = {clips:[], texts:new Map()};
              window.Audio = function(){
                const audio = document.createElement('audio');
                let url = '', paused = true, ended = false;
                Object.defineProperties(audio, {
                  src:{get:() => url, set:value => {url=value; paused=true; ended=false;}},
                  currentSrc:{get:() => url}, paused:{get:() => paused}, ended:{get:() => ended},
                });
                audio.pause = () => {paused=true;};
                audio.play = () => new Promise((resolve,reject) => {
                  audioProbe.clips.push({url, reject,
                    start:() => {paused=false; ended=false; resolve(); audio.dispatchEvent(new Event('playing'));},
                    end:() => {paused=true; ended=true; audio.dispatchEvent(new Event('ended'));},
                    fail:() => audio.dispatchEvent(new Event('error')),
                  });
                });
                return audio;
              };""")
        self.context.route("**/api/tts", lambda route: route.fulfill(body=silent_wav(), content_type="audio/wav"))
        self.page.goto(self.url, wait_until="domcontentloaded")
        self.page.locator("#recentList .open").first.wait_for()
        self.page.evaluate("""async id => {
          pref.set('view', 'text'); await openDoc(id); setView('page');
          window.clipTexts = new Map();
          const original = tts;
          tts = (text,prio) => original(text,prio).then(url => {clipTexts.set(url,text); return url;});
        }""", doc_id)

    def wait_clip(self, count):
        self.page.wait_for_function("count => audioProbe.clips.length >= count", arg=count)

    def start_clip(self, index):
        self.page.evaluate("i => audioProbe.clips[i].start()", index)

    def end_clip(self, index):
        self.page.evaluate("i => audioProbe.clips[i].end()", index)

    def assert_playback_highlight(self, clip, doc_id=PLAYBACK):
        snapshot = self.page.evaluate("""clip => ({
          spoken:clipTexts.get(audioProbe.clips[clip].url),
          text:document.querySelector('.s.now')?.textContent,
          boxes:[...document.querySelectorAll('.box.now')].map(box => {
            const page = +box.closest('.pgwrap').dataset.pg, [w,h] = S.geo.pages[page-1];
            const x = parseFloat(box.style.left) / 100 * w, y = parseFloat(box.style.top) / 100 * h;
            return [page,x,y,x + parseFloat(box.style.width) / 100 * w,y + parseFloat(box.style.height) / 100 * h];
          }),
        })""", clip)
        self.assertIn(snapshot["spoken"], snapshot["text"])
        # Read the actual PDF inside the drawn rectangles, independently of the
        # app's sentence lookup. This catches a preceding-sentence overlay.
        with pymupdf.open(self.library / f"{doc_id}.pdf") as pdf:
            pages = {page:pdf[page - 1].get_text("words") for page, *_ in snapshot["boxes"]}
            # A padded line box can just touch glyph ascenders on the next
            # line. Count word centers so such partial intersections don't
            # include text outside the visible highlight.
            highlighted = " ".join(word[4] for page, *rect in snapshot["boxes"] for word in pages[page]
                                   if pymupdf.Rect(rect).contains(pymupdf.Point((word[0]+word[2])/2, (word[1]+word[3])/2)))
        normalize = lambda text: re.sub(r"\s+", " ", text).strip()
        self.assertEqual(normalize(highlighted), normalize(snapshot["text"]))

    def test_page_highlight_follows_playing_and_stays_put_while_buffering(self):
        self.open_playback()
        self.page.locator("#play").click(); self.wait_clip(1); self.start_clip(0)
        self.assert_playback_highlight(0)
        self.end_clip(0); self.wait_clip(2)
        self.assertEqual(self.page.locator(".s.now").get_attribute("data-i"), "0")
        self.page.locator("#viewBtn").click(); self.page.locator("#viewBtn").click()
        self.assert_playback_highlight(0)
        self.start_clip(1); self.assert_playback_highlight(1)
        self.end_clip(1); self.wait_clip(3)
        self.assertEqual(self.page.locator(".s.now").get_attribute("data-i"), "1")
        self.start_clip(2); self.assert_playback_highlight(2)
        self.assertEqual(self.page.locator(".s.now").get_attribute("data-i"), "3")  # skipped caption, new page
        self.assertEqual(self.page.locator(".box.now").first.evaluate("e => e.closest('.pgwrap').dataset.pg"), "2")
        self.page.locator("#play").click()

    def test_page_highlight_survives_jumps_pause_and_late_cancelled_audio(self):
        self.open_playback()
        self.page.locator("#play").click(); self.wait_clip(1)
        self.page.locator("#next").click(); self.wait_clip(2); self.start_clip(1)
        self.page.evaluate("audioProbe.clips[0].reject(new Error('Old playback was cancelled'))")
        self.assert_playback_highlight(1)
        self.assertEqual(self.page.evaluate("S.mode"), "reading")
        # Jump by clicking a word on the actual PDF while audio is playing.
        self.page.locator('.pgwrap[data-pg="2"]').scroll_into_view_if_needed()
        point = self.page.evaluate("""() => {
          const word = S.geo.words.find(w => w[0] === 3);
          const rect = document.querySelector('.pgwrap[data-pg="2"]').getBoundingClientRect();
          const [w,h] = S.geo.pages[1];
          return {x:rect.left + (word[4]+word[6])/2/w*rect.width,
                  y:rect.top + (word[5]+word[7])/2/h*rect.height};
        }""")
        self.page.mouse.click(point["x"], point["y"])
        self.wait_clip(3); self.start_clip(2); self.assert_playback_highlight(2)
        self.assertEqual(self.page.evaluate("S.lastStarted"), 3)
        self.end_clip(2); self.wait_clip(4)  # next sentence is buffering
        self.page.locator("#play").click()
        self.assertEqual(self.page.evaluate("S.pos"), 3)
        self.assertEqual(self.page.evaluate("S.mode"), "idle")
        self.start_clip(3)  # cancelled clip must never repaint the page
        self.assert_playback_highlight(2)
        self.page.locator("#play").click(); self.wait_clip(5); self.start_clip(4)
        self.assert_playback_highlight(4)
        self.assertEqual(self.page.evaluate("S.pos"), 3)
        self.page.locator("#play").click()

    def test_audio_failure_keeps_the_sentence_instead_of_skipping_ahead(self):
        self.open_playback()
        self.page.locator("#play").click(); self.wait_clip(1); self.start_clip(0)
        self.page.evaluate("audioProbe.clips[0].fail()")
        self.page.wait_for_function("S.mode === 'idle'")
        self.assertEqual(self.page.evaluate("S.pos"), 0)
        self.assertEqual(self.page.evaluate("audioProbe.clips.length"), 1)
        self.assert_playback_highlight(0)

    def test_multipart_audio_keeps_the_same_full_sentence_highlighted(self):
        self.open_playback(MULTIPART)
        self.assertEqual(self.page.evaluate("S.sents.length"), 1)
        self.assertGreater(self.page.evaluate("pieces(speakable(S.sents[0].t)).length"), 1)
        self.page.locator("#play").click(); self.wait_clip(1); self.start_clip(0)
        self.assert_playback_highlight(0, MULTIPART)
        self.end_clip(0); self.wait_clip(2); self.start_clip(1)
        self.assert_playback_highlight(1, MULTIPART)
        self.assertEqual(self.page.evaluate("S.pos"), 0)
        self.end_clip(1)
        self.page.wait_for_function("S.mode === 'idle'")

    def test_real_audio_events_keep_page_highlights_on_the_spoken_sentence(self):
        self.open_playback(controlled=False)
        self.page.evaluate("""window.audioTrace = [];
          player.addEventListener('playing', () => setTimeout(() => {
            audioTrace.push({spoken:clipTexts.get(player.src),
              highlighted:document.querySelector('.s.now')?.textContent,
              boxes:document.querySelectorAll('.box.now').length});
          }, 0));""")
        self.page.locator("#play").click()
        self.page.wait_for_function("audioTrace.length === 4 && S.mode === 'idle'")
        for item in self.page.evaluate("audioTrace"):
            self.assertEqual(item["spoken"], item["highlighted"])
            self.assertGreater(item["boxes"], 0)

    def test_page_zoom_wheel_keeps_the_pdf_point_under_the_pointer(self):
        self.open_playback()
        point = self.page.evaluate("""() => {
          const root = document.querySelector('#reader'), page = document.querySelector('.pgwrap[data-pg="2"]');
          root.scrollTop += page.getBoundingClientRect().top - root.getBoundingClientRect().top - 40;
          const rect = page.getBoundingClientRect();
          return {x:rect.left + rect.width * .55, y:rect.top + rect.height * .3, width:rect.width};
        }""")
        self.page.mouse.move(point["x"], point["y"])
        self.page.keyboard.down("Control")
        self.page.mouse.wheel(0, -100)
        self.page.keyboard.up("Control")
        self.page.wait_for_function("width => document.querySelector('.pgwrap').clientWidth > width + 50", arg=point["width"])
        after = self.page.locator('.pgwrap[data-pg="2"]').bounding_box()
        self.assertAlmostEqual(after["x"] + after["width"] * .55, point["x"], delta=2)
        self.assertAlmostEqual(after["y"] + after["height"] * .3, point["y"], delta=2)
        self.assertGreater(self.page.locator('#reader').evaluate('el => el.scrollWidth - el.clientWidth'), 0)
        self.assertEqual(self.page.evaluate('window.visualViewport.scale'), 1)
        self.page.keyboard.down("Control")
        self.page.mouse.wheel(0, 100)
        self.page.keyboard.up("Control")
        self.page.wait_for_function("document.querySelector('#zoomReset').textContent === '100%'")
        width = self.page.locator('.pgwrap').first.bounding_box()["width"]
        before_scroll = self.page.locator('#reader').evaluate('el => el.scrollTop')
        self.page.mouse.wheel(0, 100)
        self.page.wait_for_function('top => document.querySelector("#reader").scrollTop > top + 20', arg=before_scroll)
        self.assertAlmostEqual(self.page.locator('.pgwrap').first.bounding_box()["width"], width, delta=1)

    def test_page_zoom_pinch_limits_reset_and_view_switching(self):
        self.open_playback()
        self.page.evaluate("""() => {
          const root = document.querySelector('#reader');
          const start = new Event('gesturestart', {cancelable:true}); root.dispatchEvent(start);
          const change = new Event('gesturechange', {cancelable:true}); change.scale = 100; root.dispatchEvent(change);
          if (!start.defaultPrevented || !change.defaultPrevented) throw new Error('Native browser zoom was not prevented');
        }""")
        self.assertEqual(self.page.locator('#zoomReset').inner_text(), '400%')
        self.assertTrue(self.page.locator('#zoomIn').is_disabled())
        self.page.evaluate("""() => {
          const change = new Event('gesturechange', {cancelable:true}); change.scale = .01;
          document.querySelector('#reader').dispatchEvent(change);
          document.querySelector('#reader').dispatchEvent(new Event('gestureend', {cancelable:true}));
        }""")
        self.assertEqual(self.page.locator('#zoomReset').inner_text(), '50%')
        self.assertTrue(self.page.locator('#zoomOut').is_disabled())
        self.page.locator('#zoomReset').click()
        self.assertEqual(self.page.locator('#zoomReset').inner_text(), '100%')
        self.page.locator('#reader').dispatch_event('wheel', {'ctrlKey':True,'deltaY':-60,'deltaMode':0})
        self.assertGreater(int(self.page.locator('#zoomReset').inner_text().rstrip('%')), 100)
        percent = self.page.locator('#zoomReset').inner_text()
        self.page.locator('#viewBtn').click()
        self.assertTrue(self.page.locator('#pageZoom').is_hidden())
        self.assertFalse(self.page.evaluate("""() => {
          const event = new WheelEvent('wheel', {ctrlKey:true,deltaY:-60,cancelable:true});
          document.querySelector('#reader').dispatchEvent(event); return event.defaultPrevented;
        }"""))
        self.page.locator('#viewBtn').click()
        self.assertEqual(self.page.locator('#zoomReset').inner_text(), percent)
        self.page.locator('#zoomReset').click()
        self.page.set_viewport_size({'width':1100,'height':850})
        self.page.wait_for_function("""() => {
          const root = document.querySelector('#reader'); return root.scrollWidth <= root.clientWidth + 1;
        }""")
        self.page.locator('#home').click()
        self.assertTrue(self.page.locator('#pageZoom').is_hidden())
        self.assertFalse(self.page.locator('#reader').evaluate("el => el.classList.contains('page-view')"))

    def test_page_zoom_keeps_notes_highlights_and_pdf_word_clicks_aligned(self):
        self.page.set_viewport_size({'width':1800,'height':1000})
        self.open_playback()
        self.page.evaluate("""() => {
          S.hls = [{id:'zoom-note',s1:0,s2:0,o1:0,o2:10,c:2,note:'Read this closely',text:S.sents[0].t.slice(0,10)}];
          paintAll(); renderNotes(); drawHls(); layoutNotes();
        }""")
        self.page.locator('#zoomIn').click()
        self.page.locator('#zoomIn').click()
        self.assertEqual(self.page.locator('#zoomReset').inner_text(), '144%')
        note_top = self.page.locator('.mnote').bounding_box()['y']
        highlight_top = self.page.locator('.box.hlb').first.bounding_box()['y']
        self.assertAlmostEqual(note_top, highlight_top, delta=1)
        self.page.locator('#play').click(); self.wait_clip(1); self.start_clip(0)
        self.assert_playback_highlight(0)
        point = self.page.evaluate("""() => {
          const page = document.querySelector('.pgwrap[data-pg="2"]');
          page.scrollIntoView({block:'start',inline:'start'});
          const word = S.geo.words.find(w => w[0] === 3), rect = page.getBoundingClientRect(), [w,h] = S.geo.pages[1];
          return {x:rect.left + (word[4]+word[6])/2/w*rect.width,
                  y:rect.top + (word[5]+word[7])/2/h*rect.height};
        }""")
        self.page.mouse.click(point['x'], point['y'])
        self.wait_clip(2); self.start_clip(1)
        self.assertEqual(self.page.evaluate('S.lastStarted'), 3)
        self.assert_playback_highlight(1)
        self.assertEqual(self.page.locator('.box.now').first.evaluate('el => getComputedStyle(el).boxShadow'), 'none')
        self.page.locator('#play').click()

    def test_sticky_sidebar_tracks_scrolling_and_section_clicks(self):
        self.open_article()
        self.assertEqual(self.page.locator(".toc-link").count(), 6)
        self.assertEqual(self.active().inner_text(), "Overview")
        self.assertEqual(self.page.locator(".toc-link").all_text_contents(),
                         ["Overview","1. Background","2. Methods","2.1. Participants","3. Findings","4. Conclusion"])
        self.assertEqual(self.page.locator(".toc-link").evaluate_all("links => new Set(links.map(a => a.hash)).size"), 6)
        before = self.page.locator("#contentsPanel").bounding_box()
        position = self.page.evaluate("S.pos")
        self.scroll_to_heading("2. Methods")
        after = self.page.locator("#contentsPanel").bounding_box()
        self.assertAlmostEqual(before["y"], after["y"], delta=1)
        self.page.locator(".toc-link").filter(has_text="2.1. Participants").click()
        self.page.wait_for_function("document.querySelector('.toc-link[aria-current]')?.textContent === '2.1. Participants'")
        self.assertEqual(self.page.evaluate("S.pos"), position)
        self.page.evaluate("document.querySelector('#reader').scrollTop = 0")
        self.page.wait_for_function("document.querySelector('.toc-link[aria-current]')?.textContent === 'Overview'")
        self.page.evaluate("document.querySelector('#reader').scrollTop = document.querySelector('#reader').scrollHeight")
        self.page.wait_for_function("document.querySelector('.toc-link[aria-current]')?.textContent === '4. Conclusion'")

    def test_contents_work_in_pdf_page_view(self):
        self.open_article()
        self.page.locator("#viewBtn").click()
        self.page.wait_for_function("S.view === 'page' && document.querySelectorAll('.pgwrap').length === 3")
        self.page.locator(".toc-link").filter(has_text="2. Methods").click()
        self.page.wait_for_function("document.querySelector('.toc-link[aria-current]')?.textContent === '2. Methods'")
        self.assertEqual(self.page.evaluate("S.view"), "page")
        self.assertGreater(self.page.locator("#reader").evaluate("e => e.scrollTop"), 400)
        self.page.locator("#viewBtn").click()
        self.scroll_to_heading("2. Methods")

    def test_compact_menu_supports_keyboard_navigation_and_outside_dismissal(self):
        self.page.set_viewport_size({"width":1000,"height":900})
        self.open_article()
        self.assertFalse(self.page.locator("#contentsPanel").is_visible())
        self.page.locator("#contentsToggle").click()
        self.assertTrue(self.page.locator("#contentsPanel").is_visible())
        panel, reader = self.page.locator("#contentsPanel").bounding_box(), self.page.locator("#reader").bounding_box()
        self.assertLessEqual(panel["y"] + panel["height"], reader["y"] + reader["height"])
        link = self.page.locator(".toc-link").filter(has_text="2. Methods")
        link.focus()
        self.page.keyboard.press("Space")
        self.assertEqual(self.page.evaluate("S.mode"), "idle")
        self.assertEqual(self.tts_requests, [])
        self.page.keyboard.press("Enter")
        self.page.wait_for_function("document.querySelector('.toc-link[aria-current]')?.textContent === '2. Methods'")
        self.assertFalse(self.page.locator("#contentsPanel").is_visible())
        self.page.locator("#contentsToggle").click()
        self.page.mouse.click(950, 150)
        self.assertFalse(self.page.locator("#contentsPanel").is_visible())

    def test_mobile_menu_scrollspy_and_font_size_changes(self):
        self.page.set_viewport_size({"width":390,"height":844})
        self.open_article(mobile=True)
        self.assertFalse(self.page.locator("#contentsPanel").is_visible())
        self.page.locator("#contentsToggle").click()
        self.assertTrue(self.page.locator("#contentsPanel").is_visible())
        self.page.locator(".toc-link").filter(has_text="2. Methods").click()
        self.page.wait_for_function("document.querySelector('.toc-link[aria-current]')?.textContent === '2. Methods'")
        self.assertFalse(self.page.locator("#contentsPanel").is_visible())
        self.assertEqual(self.page.locator("#contentsToggle").get_attribute("aria-expanded"), "false")
        self.page.locator("#fsUp").click()
        self.scroll_to_heading("2.1. Participants", mobile=True)
        self.page.locator("#contentsToggle").click()
        self.page.keyboard.press("Escape")
        self.assertFalse(self.page.locator("#contentsPanel").is_visible())
        self.assertTrue(self.page.locator("#contentsToggle").evaluate("e => e === document.activeElement"))
        self.assertTrue(self.page.locator("#text").evaluate("e => e.scrollWidth <= e.clientWidth"))

    def test_long_contents_scroll_independently_and_clear_for_plain_documents(self):
        self.open_article(LONG)
        self.assertEqual(self.page.locator(".toc-link").count(), 46)
        self.scroll_to_heading("Section 45")
        self.assertEqual(self.active().inner_text(), "Section 45")
        self.assertGreater(self.page.locator(".toc-list").evaluate("e => e.scrollTop"), 0)
        self.assertTrue(self.active().evaluate("e => { const a=e.getBoundingClientRect(),b=e.closest('ol').getBoundingClientRect(); return a.top>=b.top-1 && a.bottom<=b.bottom+1; }"))
        self.page.evaluate("id => openDoc(id)", PLAIN)
        self.assertTrue(self.page.locator("#contentsPanel").get_attribute("hidden") is not None)
        self.assertEqual(self.page.locator(".toc-link").count(), 0)
        self.page.evaluate("id => openDoc(id)", ARTICLE)
        self.page.wait_for_function("document.querySelectorAll('.toc-link').length === 6")
        self.scroll_to_heading("2. Methods")
        self.page.locator("#home").click()
        self.assertEqual(self.page.locator(".toc-link").count(), 0)

    def test_figures_load_at_their_captions_and_keep_text_selectable(self):
        self.open_article(FIGURES)
        self.assertEqual(self.page.locator(".doc-figure").count(), 2)
        image = self.page.locator(".doc-figure img").first
        image.scroll_into_view_if_needed()
        self.page.wait_for_function("[...document.querySelectorAll('.doc-figure img')].every(img => img.complete && img.naturalWidth > 0)")
        self.assertTrue(self.page.locator(".doc-figure-caption").first.inner_text().startswith("Figure 1:"))
        self.assertTrue(self.page.locator(".doc-figure").nth(1).locator(":scope > :first-child").evaluate("e => e.tagName === 'FIGCAPTION'"))
        self.assertEqual(self.page.locator(".figure-link").first.get_attribute("target"), "_blank")
        self.assertTrue(self.page.evaluate("S.sents.every((s,i) => el(i)?.textContent === s.t)"))
        vector = self.page.locator(".doc-figure").nth(1)
        details = vector.locator("details")
        self.assertIsNone(details.get_attribute("open"))
        self.page.evaluate("""() => {
          const i = S.figures[1].text_sentences[0], sentence = S.sents[i];
          S.hls = [{id:'figure-note',s1:i,o1:0,s2:i,o2:sentence.t.length,c:2,note:'Keep figure annotation',text:sentence.t}];
          paint(i);
        }""")
        self.assertIsNotNone(details.get_attribute("open"))
        self.assertEqual(vector.locator("mark.hl").count(), 1)
        self.assertEqual(self.page.evaluate("S.hls[0].note"), "Keep figure annotation")

    def test_figures_scale_proportionally_in_mobile_reading(self):
        self.page.set_viewport_size({"width":390,"height":844})
        self.open_article(FIGURES, mobile=True)
        image = self.page.locator(".doc-figure img").first
        image.scroll_into_view_if_needed()
        self.page.wait_for_function("document.querySelector('.doc-figure img').naturalWidth > 0")
        size = image.bounding_box()
        metadata = self.page.evaluate("S.figures[0]")
        available = self.page.locator("#text").evaluate("e => e.clientWidth - parseFloat(getComputedStyle(e).paddingLeft) - parseFloat(getComputedStyle(e).paddingRight)")
        self.assertLessEqual(size["width"], available + 1)
        self.assertAlmostEqual(size["width"] / size["height"], metadata["width"] / metadata["height"], delta=.04)
        self.assertTrue(self.page.locator("#text").evaluate("e => e.scrollWidth <= e.clientWidth"))
        self.page.locator("#fsUp").click()
        self.assertLessEqual(image.bounding_box()["width"], available + 1)

    def test_tall_figures_fit_the_viewport_without_stretching(self):
        self.open_article(TALL_FIGURE)
        image = self.page.locator(".doc-figure img").first
        image.scroll_into_view_if_needed()
        self.page.wait_for_function("document.querySelector('.doc-figure img').naturalWidth > 0")
        size = image.bounding_box()
        metadata = self.page.evaluate("S.figures[0]")
        self.assertLessEqual(size["height"], self.page.viewport_size["height"] * .7 + 1)
        self.assertAlmostEqual(size["width"] / size["height"], metadata["width"] / metadata["height"], delta=.02)

    def test_library_right_click_renames_and_preserves_saved_reading_data(self):
        state = (self.library / f"{RENAME}.state.json").read_bytes()
        self.page.goto(self.url, wait_until="domcontentloaded")
        row = self.page.locator(f'[data-library-id="{RENAME}"]')
        row.wait_for(); row.click(button="right")
        self.assertIsNone(self.page.evaluate("S.id"))
        self.page.get_by_role("menuitem", name="Rename…").click()
        field = self.page.get_by_label("Name", exact=True)
        self.assertEqual(field.input_value(), "Rename sample")
        self.assertTrue(field.evaluate("e => e.selectionStart === 0 && e.selectionEnd === e.value.length"))
        field.fill("  论文笔记 <review>  "); field.press("Enter")
        self.page.get_by_role("dialog").wait_for(state="hidden")
        self.assertEqual(row.locator(".open span").first.inner_text(), "论文笔记 <review>")
        self.assertEqual(row.locator("review").count(), 0)
        self.page.reload(wait_until="domcontentloaded")
        row.wait_for()
        self.assertEqual(row.locator(".open span").first.inner_text(), "论文笔记 <review>")
        row.locator(".open").click()
        self.page.wait_for_function("S.title === '论文笔记 <review>'")
        self.assertEqual(self.page.locator("#title").inner_text(), "论文笔记 <review>")
        self.assertEqual(self.page.evaluate("S.pos"), 3)
        self.assertEqual(self.page.evaluate("S.hls[0].note"), "Keep this note")
        self.assertEqual((self.library / f"{RENAME}.state.json").read_bytes(), state)

    def test_library_rename_supports_keyboard_and_cancellation(self):
        self.page.goto(self.url, wait_until="domcontentloaded")
        row = self.page.locator(f'[data-library-id="{RENAME}"]'); row.wait_for()
        row.locator(".open").focus(); self.page.keyboard.press("Shift+F10")
        self.assertTrue(self.page.get_by_role("menu").is_visible())
        self.page.keyboard.press("Enter")
        self.page.get_by_label("Name", exact=True).fill("Discard this edit")
        self.page.keyboard.press("Escape")
        self.page.get_by_role("dialog").wait_for(state="hidden")
        self.assertEqual(server.load_doc(RENAME)["title"], "Rename sample")
        row.click(button="right"); self.page.keyboard.press("Escape")
        self.assertFalse(self.page.get_by_role("menu").is_visible())
        self.assertTrue(row.locator(".open").evaluate("e => e === document.activeElement"))

    def test_library_rename_validation_and_server_error_keep_the_old_name(self):
        self.page.goto(self.url, wait_until="domcontentloaded")
        row = self.page.locator(f'[data-library-id="{RENAME}"]'); row.wait_for(); row.click(button="right")
        self.page.get_by_role("menuitem", name="Rename…").click()
        field = self.page.get_by_label("Name", exact=True)
        field.fill("   "); self.page.get_by_role("button", name="Save", exact=True).click()
        self.assertEqual(self.page.get_by_role("alert").inner_text(), "Enter a name.")
        self.context.route("**/api/doc/" + RENAME, lambda route: route.fulfill(status=500, body="Internal server error"))
        field.fill("A name that cannot be saved")
        self.page.get_by_role("button", name="Save", exact=True).click()
        self.page.get_by_role("alert").wait_for()
        self.assertIn("Couldn’t save", self.page.get_by_role("alert").inner_text())
        self.assertEqual(row.locator(".open span").first.inner_text(), "Rename sample")
        self.assertEqual(server.load_doc(RENAME)["title"], "Rename sample")
        self.assertTrue(self.page.get_by_role("button", name="Cancel").is_enabled())
        self.page.get_by_role("button", name="Cancel").click()
        self.assertFalse(self.page.get_by_role("dialog").is_visible())

    def test_mobile_library_more_menu_can_rename_long_titles(self):
        self.page.set_viewport_size({"width":390,"height":844})
        self.page.goto(self.url + "/m", wait_until="domcontentloaded")
        row = self.page.locator(f'[data-library-id="{RENAME}"]'); row.wait_for()
        row.locator(".library-more").click()
        menu = self.page.get_by_role("menu").bounding_box()
        self.assertLessEqual(menu["x"] + menu["width"], 390)
        self.page.get_by_role("menuitem", name="Rename…").click()
        title = "手机资料库 — " + "A" * 170
        self.page.get_by_label("Name", exact=True).fill(title)
        self.page.get_by_role("button", name="Save", exact=True).click()
        self.page.get_by_role("dialog").wait_for(state="hidden")
        self.assertEqual(row.locator(".library-open span").first.inner_text(), title)
        self.assertTrue(self.page.locator("#libList").evaluate("e => e.scrollWidth <= e.clientWidth"))
        row.locator(".library-more").click(); row.locator(".library-more").click()
        self.assertFalse(self.page.get_by_role("menu").is_visible())


if __name__ == "__main__":
    unittest.main()
