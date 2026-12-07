"""Reproduce stale sentence/geometry HTTP caches in a real browser.

These checks intentionally avoid Playwright request routing: enabling routing
disables the HTTP cache and hides the preceding-sentence regression.
"""
import copy
import json
import re
import socket
import threading
import time
import unittest
from unittest.mock import patch

import pymupdf
import uvicorn
from fastapi.testclient import TestClient
from starlette.responses import JSONResponse, Response

import server
import test_contents_browser as fixtures


class CachedImport:
    """First serve an older, fresh-cacheable import; later serve current data."""

    def __init__(self, library, kind):
        self.target = f"/api/{kind}/{fixtures.PLAYBACK}"
        self.requests = 0
        if kind == "geo":
            self.current = json.loads((library / f"{fixtures.PLAYBACK}.geo.json").read_text())
            self.older = copy.deepcopy(self.current)
            # Older parsers could split a title into two sentences. Their
            # coordinates then highlight sentence N-1 when asked for N.
            for word in self.older["words"]:
                word[0] += 1
        else:
            doc = json.loads((library / f"{fixtures.PLAYBACK}.json").read_text())
            self.current = {"doc":doc, "state":{"pos":0,"hls":[],"chat":[]}}
            self.older = copy.deepcopy(self.current)
            self.older["doc"]["sents"].insert(0, {"t":"An older split title", "p":1,"g":-1,"h":1})

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if path == self.target:
            self.requests += 1
            response = JSONResponse(self.older if self.requests == 1 else self.current,
                                    headers={"Cache-Control":"public, max-age=3600"})
        elif path == "/api/config":
            response = JSONResponse({"voices":["af_heart"],"voice":"af_heart","tts_ok":True,"ai_ok":False})
        elif path == "/api/tts":
            response = Response(fixtures.silent_wav(.5), media_type="audio/wav")
        elif path.startswith("/api/state/"):
            response = JSONResponse({"ok":True})
        else:
            return await server.app(scope, receive, send)
        await response(scope, receive, send)


@unittest.skipUnless(fixtures.HAS_PLAYWRIGHT, "Playwright is an optional browser-test dependency")
class ReaderCacheBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = fixtures.ContentsBrowserTests
        cls.fixture.setUpClass()

    @classmethod
    def tearDownClass(cls):
        cls.fixture.tearDownClass()

    def test_old_cached_import_cannot_shift_the_spoken_sentence_highlight(self):
        for kind in ("geo", "doc"):
            with self.subTest(cached=kind):
                probe = CachedImport(self.fixture.library, kind)
                sock = socket.socket()
                sock.bind(("127.0.0.1", 0))
                url = f"http://127.0.0.1:{sock.getsockname()[1]}"
                http = uvicorn.Server(uvicorn.Config(probe, log_level="error", lifespan="off"))
                thread = threading.Thread(target=http.run, kwargs={"sockets":[sock]}, daemon=True)
                thread.start()
                context = None
                try:
                    deadline = time.monotonic() + 5
                    while not http.started and time.monotonic() < deadline:
                        time.sleep(.02)
                    self.assertTrue(http.started)
                    context = self.fixture.browser.new_context(viewport={"width":1440,"height":1000})
                    context.add_init_script("addEventListener('pagehide', event => event.stopImmediatePropagation(), {capture:true})")
                    page = context.new_page()
                    page.set_default_timeout(8000)
                    page.goto(url, wait_until="domcontentloaded")
                    page.locator("#recentList .open").first.wait_for()
                    # Prime a genuine browser cache, then verify it is fresh
                    # enough to be reused without a second server request.
                    page.evaluate("path => fetch(path).then(r => r.json())", probe.target)
                    page.evaluate("path => fetch(path).then(r => r.json())", probe.target)
                    self.assertEqual(probe.requests, 1)
                    page.evaluate("""async id => {
                      pref.set('view','text'); await openDoc(id); setView('page');
                      S.pos = 1;
                      window.clipTexts = new Map(); window.startedClip = null;
                      const original = tts;
                      tts = (text,prio) => original(text,prio).then(url => {clipTexts.set(url,text); return url;});
                      player.addEventListener('playing', () => setTimeout(() => {
                        startedClip = {spoken:clipTexts.get(player.src),
                          boxes:[...document.querySelectorAll('.box.now')].map(box => {
                            const pg = +box.closest('.pgwrap').dataset.pg, [w,h] = S.geo.pages[pg-1];
                            const x = parseFloat(box.style.left)/100*w, y = parseFloat(box.style.top)/100*h;
                            return [pg,x,y,x+parseFloat(box.style.width)/100*w,y+parseFloat(box.style.height)/100*h];
                          })};
                        pauseReading();
                      }, 0), {once:true});
                    }""", fixtures.PLAYBACK)
                    page.locator("#play").click()
                    page.wait_for_function("startedClip !== null")
                    snapshot = page.evaluate("startedClip")
                    with pymupdf.open(self.fixture.library / f"{fixtures.PLAYBACK}.pdf") as pdf:
                        words = {pg:pdf[pg-1].get_text("words") for pg, *_ in snapshot["boxes"]}
                        covered = " ".join(word[4] for pg, *rect in snapshot["boxes"] for word in words[pg]
                                           if pymupdf.Rect(rect).contains(pymupdf.Point((word[0]+word[2])/2, (word[1]+word[3])/2)))
                    self.assertEqual(snapshot["spoken"], "The second sentence explains a different blue result.")
                    self.assertEqual(re.sub(r"\s+", " ", covered).strip(), snapshot["spoken"])
                    self.assertEqual(probe.requests, 2, "Opening the PDF must bypass the older cached import")
                finally:
                    if context:
                        context.close()
                    http.should_exit = True
                    thread.join(timeout=5)

    def test_mutable_reader_responses_are_fresh_but_page_images_remain_cacheable(self):
        with patch.object(server, "prerender"), TestClient(server.app) as client:
            for path in ("/", "/m", "/api/library", f"/api/doc/{fixtures.PLAYBACK}", f"/api/geo/{fixtures.PLAYBACK}"):
                with self.subTest(path=path):
                    response = client.get(path)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.headers.get("Cache-Control"), "no-store")
            image = client.get(f"/api/page/{fixtures.PLAYBACK}/1")
            self.assertEqual(image.status_code, 200)
            self.assertIn("max-age=86400", image.headers["Cache-Control"])


if __name__ == "__main__":
    unittest.main()
