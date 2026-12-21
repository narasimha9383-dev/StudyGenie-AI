"""Deterministic PDF layout smoke test; it never calls an LLM or external API."""
import json
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from services.pdf_renderer import render_study_material_pdf  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "sample_document.json"
OUTPUT = ROOT / "tests" / "fixtures" / "sample_document.pdf"


class PdfLayoutTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        render_study_material_pdf(
            file_path=OUTPUT,
            title=fixture.get("title") or "Study Material",
            notes=fixture.get("notes") or {},
            questions=fixture.get("questions_answers") or [],
            generation_type="qa",
        )
        cls.output = OUTPUT

    def test_fixture_is_static(self):
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.assertIn("questions_answers", fixture)
        self.assertTrue(self.output.exists())

    def test_pdf_has_content_and_no_bad_layout_tokens(self):
        data = self.output.read_bytes()
        self.assertTrue(data.startswith(b"%PDF"))
        self.assertGreater(len(data), 1000)
        self.assertNotIn(b"Generated using AI", data)

    def test_renderer_is_pure_python_and_not_an_llm_path(self):
        renderer = (BACKEND_DIR / "services" / "pdf_renderer.py").read_text(encoding="utf-8")
        self.assertIn("def render_study_material_pdf", renderer)
        self.assertNotIn("generate_materials", renderer)


if __name__ == "__main__":
    unittest.main()
