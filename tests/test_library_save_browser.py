"""Save library PDFs through a file picker or a named browser download."""
import unittest

import pymupdf

import test_contents_browser as fixtures
import server


PICKER = """window.saveProbe={options:null,chunks:[],closed:false,opened:false};
  window.showSaveFilePicker=async options=>{
    saveProbe.options=options;
    return {name:options.suggestedName,createWritable:async()=>{
      saveProbe.opened=true;
      return new WritableStream({write:chunk=>saveProbe.chunks.push(Array.from(chunk)),close:()=>{saveProbe.closed=true;}});
    }};
  };"""


@unittest.skipUnless(fixtures.HAS_PLAYWRIGHT,"Playwright is an optional browser-test dependency")
class LibrarySaveBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture=fixtures.ContentsBrowserTests
        cls.fixture.setUpClass()
        for extension in ("pdf","geo.json"):
            (cls.fixture.library/f"{fixtures.RENAME}.{extension}").write_bytes((cls.fixture.library/f"{fixtures.ARTICLE}.{extension}").read_bytes())

    @classmethod
    def tearDownClass(cls):
        cls.fixture.tearDownClass()

    def setUp(self):
        self.case=self.fixture();self.case.setUp()
        self.page,self.context=self.case.page,self.case.context
        self.source=self.fixture.library/f"{fixtures.RENAME}.pdf"
        self.state=self.fixture.library/f"{fixtures.RENAME}.state.json"
        self.original_pdf,self.original_state=self.source.read_bytes(),self.state.read_bytes()

    def tearDown(self):
        self.assertEqual(self.source.read_bytes(),self.original_pdf)
        self.assertEqual(self.state.read_bytes(),self.original_state)
        self.case.tearDown()

    def open_library(self,mobile=False,picker=False):
        self.page.set_viewport_size({"width":390,"height":844} if mobile else {"width":1440,"height":1000})
        self.page.goto(self.fixture.url+('/m' if mobile else '/'),wait_until="domcontentloaded")
        self.row=self.page.locator(f'[data-library-id="{fixtures.RENAME}"]');self.row.wait_for()
        self.page.evaluate("() => {" + PICKER + "}" if picker else "window.showSaveFilePicker=undefined;")

    def save_menu(self):
        self.row.locator('.library-more').click()
        self.page.get_by_role('menuitem',name='Save as…').click()

    def assert_pdf_notes(self,data):
        with pymupdf.open(stream=data,filetype='pdf') as pdf:
            self.assertEqual(len(pdf),3)
            notes=[annotation.info['content'] for page in pdf for annotation in page.annots() or []]
            self.assertIn('Keep this note',notes)

    def test_native_save_uses_the_renamed_title_and_includes_saved_notes(self):
        self.open_library(picker=True)
        self.row.locator('.library-more').click()
        self.page.get_by_role('menuitem',name='Rename…').click()
        self.page.get_by_label('Name',exact=True).fill('论文笔记 <review>')
        self.page.get_by_role('button',name='Save',exact=True).click()
        self.page.get_by_role('dialog').wait_for(state='hidden')
        self.row.locator('.library-more').focus();self.page.keyboard.press('Shift+F10')
        self.page.keyboard.press('ArrowDown');self.page.keyboard.press('Enter')
        self.page.wait_for_function('saveProbe.closed')
        self.assertEqual(self.page.evaluate('saveProbe.options.suggestedName'),'论文笔记 _review_.pdf')
        data=bytes(self.page.evaluate('saveProbe.chunks.flat()'))
        self.assert_pdf_notes(data)
        self.assertIsNone(self.page.evaluate('S.id'))
        self.assertFalse(self.page.get_by_role('menu').is_visible())
        self.assertEqual(self.row.locator('.open span').first.inner_text(),'论文笔记 <review>')

    def test_named_download_works_on_desktop_and_mobile_without_a_picker(self):
        for mobile in (False,True):
            with self.subTest(mobile=mobile):
                self.open_library(mobile=mobile)
                self.save_menu()
                name=self.page.get_by_label('File name',exact=True)
                self.assertEqual(name.input_value(),'Rename sample.pdf')
                name.fill('我的论文')
                with self.page.expect_download() as pending:
                    self.page.get_by_role('button',name='Save',exact=True).click()
                download=pending.value
                self.assertEqual(download.suggested_filename,'我的论文.pdf')
                self.assert_pdf_notes(download.path().read_bytes())
                self.page.get_by_role('dialog').wait_for(state='hidden')
                self.assertEqual(server.load_doc(fixtures.RENAME)['title'],'Rename sample')

    def test_cancelling_save_as_does_not_fetch_or_save_a_pdf(self):
        self.open_library(picker=True)
        self.page.evaluate("() => {window.showSaveFilePicker=async()=>{throw new DOMException('Cancelled','AbortError');};}")
        requests=[]
        self.context.route('**/api/export/**',lambda route:(requests.append(route.request.url),route.abort()))
        self.save_menu()
        self.assertFalse(self.page.get_by_role('dialog').is_visible())
        self.assertTrue(self.row.locator('.library-more').is_enabled())
        self.page.evaluate('window.showSaveFilePicker=undefined')
        self.save_menu()
        self.page.get_by_label('File name',exact=True).fill('Discarded.pdf')
        self.page.keyboard.press('Escape')
        self.page.get_by_role('dialog').wait_for(state='hidden')
        self.assertEqual(requests,[])

    def test_blocked_native_picker_offers_the_download_dialog(self):
        self.open_library(picker=True)
        self.page.evaluate("() => {window.showSaveFilePicker=async()=>{throw new DOMException('Embedded browser','SecurityError');};}")
        self.save_menu()
        self.assertEqual(self.page.get_by_label('File name',exact=True).input_value(),'Rename sample.pdf')
        self.page.get_by_role('button',name='Cancel',exact=True).click()

    def test_export_failure_keeps_the_filename_and_allows_retry(self):
        self.open_library()
        self.context.route('**/api/export/**',lambda route:route.fulfill(status=404,json={'detail':'Source PDF is unavailable.'}))
        self.save_menu()
        field=self.page.get_by_label('File name',exact=True);field.fill('My copy.pdf')
        self.page.get_by_role('button',name='Save',exact=True).click()
        self.page.get_by_role('alert').wait_for()
        self.assertEqual(self.page.get_by_role('alert').inner_text(),'Source PDF is unavailable.')
        self.assertEqual(field.input_value(),'My copy.pdf')
        self.assertTrue(self.page.get_by_role('button',name='Save',exact=True).is_enabled())
        self.assertTrue(self.page.get_by_role('button',name='Cancel',exact=True).is_enabled())
        self.page.get_by_role('button',name='Cancel',exact=True).click()

    def test_native_export_failure_does_not_write_an_empty_file(self):
        self.open_library(picker=True)
        self.context.route('**/api/export/**',lambda route:route.fulfill(status=500,body='Export failed'))
        self.save_menu()
        self.page.get_by_role('alert').wait_for()
        self.assertIn('Couldn’t prepare this PDF',self.page.get_by_role('alert').inner_text())
        self.assertFalse(self.page.evaluate('saveProbe.opened'))
        self.assertTrue(self.row.locator('.library-more').is_enabled())


if __name__=='__main__':
    unittest.main()
