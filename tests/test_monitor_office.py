import json
from pathlib import Path
import tempfile
import unittest
from core.monitoring import Recorder
from actions.office_documents import office_documents


class MonitorOfficeTests(unittest.TestCase):
    def test_monitor_requires_source(self):
        recorder = Recorder()
        with self.assertRaises(ValueError):
            recorder.start()
        self.assertIsNone(recorder.thread)

    def test_word_format_and_original_preserved(self):
        from docx import Document
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'source.docx'
            doc = Document()
            run = doc.add_paragraph().add_run('Original heading')
            run.bold = True
            doc.save(path)
            original = path.read_bytes()
            result = json.loads(office_documents({'path': str(path), 'action': 'replace', 'old_text': 'Original', 'new_text': 'Updated'}))
            changed = Document(result['output'])
            self.assertTrue(changed.paragraphs[0].runs[0].bold)
            self.assertEqual(changed.paragraphs[0].text, 'Updated heading')
            self.assertEqual(path.read_bytes(), original)

    def test_pdf_extract_order_and_bounds(self):
        from pypdf import PdfWriter, PdfReader
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'source.pdf'
            writer = PdfWriter()
            writer.add_blank_page(width=100, height=100)
            writer.add_blank_page(width=200, height=200)
            with path.open('wb') as stream:
                writer.write(stream)
            result = json.loads(office_documents({'path': str(path), 'action': 'extract_pages', 'pages': [2,1]}))
            self.assertEqual(float(PdfReader(result['output']).pages[0].mediabox.width), 200)
            with self.assertRaises(ValueError):
                office_documents({'path': str(path), 'action': 'extract_pages', 'pages': [0]})
