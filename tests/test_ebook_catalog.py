"""Offline builder and reader tests with synthetic Project Gutenberg RDF."""

import io
import tarfile
from xml.sax.saxutils import escape

import pytest

from anetbbs.features.ebook_catalog import CatalogUnavailable, build_index, get, search


def edition(book_id, title, author, formats):
    files = ''.join(f'''<dcterms:hasFormat><pgterms:file rdf:about="{href}">
        <dcterms:format><rdf:Description><rdf:value>{mime}</rdf:value></rdf:Description></dcterms:format>
        </pgterms:file></dcterms:hasFormat>''' for href, mime in formats)
    return f'''<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
        xmlns:dcterms="http://purl.org/dc/terms/" xmlns:pgterms="http://www.gutenberg.org/2009/pgterms/">
        <pgterms:ebook rdf:about="ebooks/{book_id}">
            <dcterms:title>{escape(title)}</dcterms:title>
            <dcterms:creator><pgterms:agent><pgterms:name>{escape(author)}</pgterms:name></pgterms:agent></dcterms:creator>
            <dcterms:language><rdf:Description><rdf:value>es</rdf:value></rdf:Description></dcterms:language>
            <pgterms:downloads>12</pgterms:downloads>{files}
        </pgterms:ebook></rdf:RDF>'''


def archive(path, records):
    with tarfile.open(path, 'w:bz2') as stream:
        for book_id, record in records:
            body = record.encode('utf-8')
            member = tarfile.TarInfo(f'cache/epub/{book_id}/pg{book_id}.rdf')
            member.size = len(body)
            stream.addfile(member, io.BytesIO(body))
    return path


def gutenberg(book_id, title='Don Quijote', author='Cervántes Saavedra, Miguel de'):
    return edition(book_id, title, author, [
        (f'https://www.gutenberg.org/files/{book_id}/{book_id}.txt', 'text/plain; charset=us-ascii'),
        (f'http://www.gutenberg.org/ebooks/{book_id}.txt.utf-8', 'text/plain; charset=utf-8'),
    ])


def test_offline_search_folds_accents_and_punctuation_and_preserves_metadata(tmp_path):
    index = tmp_path / 'books.sqlite3'
    source = archive(tmp_path / 'catalog.tar.bz2', [
        (2000, gutenberg(2000)),
        (2001, gutenberg(2001, 'Música, poesía y vida', 'José Muñoz')),
        (2002, edition(2002, 'Sin texto', 'Ejemplo', [
            ('https://www.gutenberg.org/ebooks/2002.txt.utf-8', 'application/epub+zip'),
            ('https://example.invalid/ebooks/2002.txt.utf-8', 'text/plain'),
        ])),
    ])
    assert build_index(source, index) == 2
    quijote, = search(index, 'DÓN, QUÍJOTE')
    assert quijote == {
        'source': 'gutenberg', 'source_id': '2000', 'title': 'Don Quijote',
        'author': 'Cervántes Saavedra, Miguel de', 'languages': ['es'], 'download_count': 12,
    }
    assert search(index, 'miguel cervantes') == [quijote]
    assert search(index, 'mUSICA poesia jose munoz')[0]['source_id'] == '2001'
    assert get(index, '2000') == {**quijote, 'text_url': 'https://www.gutenberg.org/ebooks/2000.txt.utf-8'}
    assert search(index, 'sin texto') == []
    assert get(index, '2002') is None


def test_failed_refresh_leaves_the_existing_index_readable_and_byte_exact(tmp_path):
    index = tmp_path / 'books.sqlite3'
    valid_source = archive(tmp_path / 'valid.tar.bz2', [(2000, gutenberg(2000))])
    assert build_index(valid_source, index) == 1
    before = index.read_bytes()
    invalid_source = archive(tmp_path / 'invalid.tar.bz2', [(2001, gutenberg(2001)), (2002, '<wrong/>')])
    with pytest.raises(ValueError, match='Invalid metadata'):
        build_index(invalid_source, index)
    assert index.read_bytes() == before
    assert search(index, 'don quijote')[0]['source_id'] == '2000'
    assert not list(tmp_path.glob('.books.sqlite3-*'))


def test_successful_refresh_replaces_the_index_as_a_whole(tmp_path):
    index = tmp_path / 'books.sqlite3'
    build_index(archive(tmp_path / 'first.tar.bz2', [(2000, gutenberg(2000))]), index)
    build_index(archive(tmp_path / 'second.tar.bz2', [(2001, gutenberg(2001, 'Quijote de la Mancha'))]), index)
    assert get(index, '2000') is None
    assert search(index, 'quijote')[0]['source_id'] == '2001'


def test_missing_or_unrecognized_index_can_be_distinguished_from_no_matches(tmp_path):
    index = tmp_path / 'books.sqlite3'
    with pytest.raises(CatalogUnavailable):
        search(index, 'Quijote')
    index.write_bytes(b'Not a catalogue')
    with pytest.raises(CatalogUnavailable):
        get(index, '2000')
