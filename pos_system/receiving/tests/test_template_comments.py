"""Django's {# #} comments are single-line: one that spans lines is printed on the page."""
import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase


class TemplateCommentTests(SimpleTestCase):
    def test_no_multiline_hash_comments(self):
        bad = []
        for folder in settings.TEMPLATES[0]['DIRS']:
            for path in Path(folder).rglob('*.html'):
                text = path.read_text(encoding='utf-8', errors='replace')
                for m in re.finditer(r'\{#(.*?)#\}', text, re.S):
                    if '\n' in m.group(1):
                        bad.append(f'{path}:{text[:m.start()].count(chr(10)) + 1}')
        self.assertEqual(bad, [], 'Use {% comment %} for comments that span lines')
