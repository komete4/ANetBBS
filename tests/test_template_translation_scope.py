"""Populated template rows must not shadow the global translator."""
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader, nodes
import pytest

from anetbbs.models import Tagline, TicFile


TEMPLATES = Path(__file__).resolve().parents[1] / 'anetbbs' / 'templates'


def render(name, **context):
    calls = []

    def translate(key, source, **values):
        calls.append((key, source))
        if key == 'admin.daily.delete_lower':
            return 'translated-delete'
        return source.format(**values) if values else source

    environment = Environment(loader=ChoiceLoader([
        DictLoader({'base.html': '{% block content %}{% endblock %}'}),
        FileSystemLoader(str(TEMPLATES)),
    ]), autoescape=True)
    environment.filters['eastern'] = lambda value, pattern: value.strftime(pattern)
    environment.globals.update(t=translate, csrf_token=lambda: 'render-only-csrf',
                               url_for=lambda endpoint, **values: '/' + endpoint)
    return environment.get_template(name).render(**context), calls


def test_populated_tagline_actions_use_translator_and_preserve_model_row():
    row = Tagline(id=27, text='Original <b>custom</b> & body', is_active=True,
                  created_at=datetime(2026, 12, 8, 12, 30))
    before = (row.id, row.text, row.is_active, row.created_at)
    html, calls = render('admin/taglines.html', taglines=[row])
    assert ('admin.daily.delete_lower', 'delete') in calls
    assert 'translated-delete' in html
    assert 'name="tagline_id" value="27"' in html
    assert 'Original &lt;b&gt;custom&lt;/b&gt; &amp; body' in html
    assert (row.id, row.text, row.is_active, row.created_at) == before


@pytest.mark.parametrize('status', ['filed', 'pending', 'error', None])
def test_tic_log_translation_with_real_model_rows_and_empty_state(status):
    row = TicFile(id=31, status=status, filename='owned-fixture.txt', area_tag='LAB',
                  size_bytes=123, from_address='1:2/3', error_message='',
                  received_at=datetime(2026, 12, 8, 12, 30)) if status else None
    pagination = SimpleNamespace(items=[row] if row else [], pages=1)
    before = (row.id, row.status, row.filename) if row else None
    html, calls = render('admin/tic_log.html', pagination=pagination)
    assert 'older than {days} day(s)?' in html
    if status:
        assert 'owned-fixture.txt' in html and '123' in html
        assert (row.id, row.status, row.filename) == before
    if status in ('filed', 'pending'):
        assert ('transfer.ui.' + status, status) in calls
    if status is None:
        assert ('transfer.ui.no_tic', 'No TICs received yet.') in calls
        assert 'No TICs received yet.' in html


def test_local_bindings_do_not_hide_template_translation_calls():
    environment = Environment()
    shadowed = []
    for path in sorted(TEMPLATES.rglob('*.html')):
        tree = environment.parse(path.read_text(encoding='utf-8'))
        loop_targets = set()
        for loop in tree.find_all(nodes.For):
            targets = [loop.target, *loop.target.find_all(nodes.Name)]
            loop_targets.update(id(node) for node in targets if isinstance(node, nodes.Name))
            if not any(isinstance(node, nodes.Name) and node.name == 't' for node in targets):
                continue
            for body in (*loop.body, *loop.else_):
                calls = [body, *body.find_all(nodes.Call)]
                if any(isinstance(call, nodes.Call) and isinstance(call.node, nodes.Name)
                       and call.node.name == 't' for call in calls):
                    shadowed.append((str(path.relative_to(TEMPLATES)), loop.lineno, 'loop call'))
        # A harmless local row variable without translation calls is allowed.
        # Other set/with/macro/import bindings must not replace the global helper.
        for node in tree.find_all(nodes.Name):
            if node.name == 't' and node.ctx in ('store', 'param') and id(node) not in loop_targets:
                shadowed.append((str(path.relative_to(TEMPLATES)), node.lineno, node.ctx))
        for node in tree.find_all(nodes.Macro):
            if node.name == 't':
                shadowed.append((str(path.relative_to(TEMPLATES)), node.lineno, 'macro'))
        for node in tree.find_all((nodes.Import, nodes.FromImport)):
            targets = [node.target] if isinstance(node, nodes.Import) else [
                value[1] if isinstance(value, tuple) else value for value in node.names]
            if 't' in targets:
                shadowed.append((str(path.relative_to(TEMPLATES)), node.lineno, 'import'))
    assert shadowed == []
