"""Private candidate notes must not be served by the public docs blueprint."""
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from flask import Flask

from anetbbs.web.docs import _list_docs, _PRIVATE_DOC_SLUGS, docs_bp


class PrivateCandidateDocsTests(unittest.TestCase):
    def test_private_notes_are_excluded_but_custom_guides_still_listed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for slug in (*_PRIVATE_DOC_SLUGS,
                         *(slug.upper() for slug in _PRIVATE_DOC_SLUGS),
                         'custom-sysop-guide'):
                (root / (slug + '.md')).write_text('# ' + slug, encoding='utf-8')
            with patch('anetbbs.web.docs._docs_dir', return_value=root):
                self.assertEqual([x['slug'] for x in _list_docs()], ['custom-sysop-guide'])

    def test_direct_urls_are_unavailable_even_when_docs_are_public(self):
        app = Flask(__name__)
        app.config['DOCS_PUBLIC_ENABLED'] = True
        app.register_blueprint(docs_bp)
        client = app.test_client()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            variants = [variant for slug in _PRIVATE_DOC_SLUGS
                        for variant in (slug, slug.upper(), slug.title())]
            for slug in variants:
                (root / (slug + '.md')).write_text('# PRIVATE REVIEW', encoding='utf-8')
            with patch('anetbbs.web.docs._docs_dir', return_value=root):
                for slug in variants:
                    with self.subTest(slug=slug):
                        response = client.get('/docs/' + slug)
                        self.assertEqual(response.status_code, 404)
                        self.assertNotIn(b'PRIVATE REVIEW', response.data)
