"""Local catalogue of plain-text Project Gutenberg editions."""

import argparse
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tarfile
import tempfile
from threading import Event, Timer
import unicodedata
from urllib.parse import urlsplit, urlunsplit
import xml.etree.ElementTree as ET


CATALOG_FILENAME = 'ebook_catalog.sqlite3'
CATALOG_URL = 'https://www.gutenberg.org/cache/epub/feeds/rdf-files.tar.bz2'
_APPLICATION_ID = 0x414E4542
_SCHEMA_VERSION = 1
_MAX_DOWNLOAD_BYTES = 192 * 1024**2
_DOWNLOAD_TIMEOUT = 300
_MAX_ARCHIVE_BYTES = 2 * 1024**3
_MAX_RECORD_BYTES = 2 * 1024**2
_RDF_MEMBER = re.compile(r'cache/epub/([1-9][0-9]*)/pg\1\.rdf')
_NS = {
    'dc': 'http://purl.org/dc/terms/',
    'pg': 'http://www.gutenberg.org/2009/pgterms/',
    'rdf': 'http://www.w3.org/1999/02/22-rdf-syntax-ns#',
}
_ABOUT = '{' + _NS['rdf'] + '}about'


class CatalogUnavailable(RuntimeError):
    """The local catalogue is missing, unreadable or has another schema."""


def _search_key(value):
    folded = unicodedata.normalize('NFKD', value.casefold())
    text = ''.join(char if char.isalnum() else ' ' for char in folded
                   if not unicodedata.category(char).startswith('M'))
    return ' '.join(text.split())


def _text_url(edition, source_id):
    candidates = []
    for file in edition.findall('dc:hasFormat/pg:file', _NS):
        href = file.get(_ABOUT, '')
        try:
            parsed = urlsplit(href)
        except ValueError:
            continue
        if (parsed.scheme not in ('http', 'https') or
                parsed.netloc.lower() not in ('gutenberg.org', 'www.gutenberg.org') or
                parsed.query or parsed.fragment):
            continue
        path = parsed.path
        # Use the formats advertised by each edition. The generated UTF-8
        # text is preferred to an original plain ASCII source file.
        generated = path in (f'/ebooks/{source_id}.txt.utf-8', f'/cache/epub/{source_id}/pg{source_id}.txt')
        original = path in (f'/files/{source_id}/{source_id}-0.txt', f'/files/{source_id}/{source_id}.txt')
        if not (generated or original):
            continue
        media_types = [node.text for node in file.findall('dc:format//rdf:value', _NS) if node.text]
        for media_type in media_types:
            mime, _, parameters = media_type.lower().partition(';')
            charset = re.search(r'\bcharset\s*=\s*["\']?([\w-]+)', parameters)
            if mime.strip() != 'text/plain' or (charset and charset[1] not in ('utf-8', 'us-ascii', 'ascii')):
                continue
            if original and not charset:
                continue
            rank = 0 if generated else 1
            if charset and charset[1] in ('us-ascii', 'ascii'):
                rank += 2
            candidates.append((rank, urlunsplit(('https', parsed.netloc.lower(), path, '', ''))))
    return min(candidates, default=(0, None))[1]


def _record(body, source_id):
    text = body.decode('utf-8-sig')
    if '<!DOCTYPE' in text or '<!ENTITY' in text:
        raise ValueError(f'Unsupported XML declaration for edition {source_id}')
    edition = ET.fromstring(text).find('pg:ebook', _NS)
    if edition is None or edition.get(_ABOUT) != f'ebooks/{source_id}':
        raise ValueError(f'Invalid metadata for edition {source_id}')
    title = ' '.join(edition.findtext('dc:title', '', _NS).split())
    url = _text_url(edition, source_id)
    if not title or not url:
        return None
    authors = dict.fromkeys(node.text.strip() for node in edition.findall('dc:creator/pg:agent/pg:name', _NS)
                            if node.text and node.text.strip())
    author = ', '.join(authors) or 'Unknown'
    languages = list(dict.fromkeys(node.text.strip() for node in edition.findall('dc:language//rdf:value', _NS)
                                    if node.text and node.text.strip()))
    downloads = edition.findtext('pg:downloads', '', _NS).strip()
    return (int(source_id), title, author, json.dumps(languages), url,
            int(downloads) if downloads.isascii() and downloads.isdecimal() and len(downloads) <= 9 else 0,
            _search_key(title), _search_key(author))


def _records(archive_path):
    expanded_bytes = 0
    with tarfile.open(archive_path, mode='r|*') as archive:
        for member in archive:
            expanded_bytes += member.size
            if expanded_bytes > _MAX_ARCHIVE_BYTES:
                raise ValueError('The catalogue archive is too large')
            match = _RDF_MEMBER.fullmatch(member.name)
            if not match:
                continue
            if not member.isfile() or not 0 < member.size <= _MAX_RECORD_BYTES:
                raise ValueError(f'Invalid RDF archive member for edition {match[1]}')
            with archive.extractfile(member) as stream:
                record = _record(stream.read(), match[1])
            if record is not None:
                yield record


def build_index(archive_path, destination):
    """Build from an official RDF archive and publish only a validated index."""
    destination = Path(destination)
    fd, filename = tempfile.mkstemp(prefix='.' + destination.name + '-', dir=destination.parent)
    os.close(fd)
    staged = Path(filename)
    try:
        with closing(sqlite3.connect(staged)) as conn:
            conn.execute(f'PRAGMA application_id={_APPLICATION_ID}')
            conn.execute(f'PRAGMA user_version={_SCHEMA_VERSION}')
            conn.execute('''CREATE TABLE books (
                id INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                author TEXT NOT NULL,
                languages TEXT NOT NULL,
                text_url TEXT NOT NULL,
                download_count INTEGER NOT NULL,
                title_key TEXT NOT NULL,
                author_key TEXT NOT NULL
            )''')
            conn.executemany('INSERT INTO books VALUES (?, ?, ?, ?, ?, ?, ?, ?)', _records(archive_path))
            count, = conn.execute('SELECT COUNT(*) FROM books').fetchone()
            if not count or conn.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                raise ValueError('The catalogue index is empty or invalid')
            conn.commit()
        # Windows needs a writable handle for fsync even though SQLite has closed it.
        with staged.open('r+b') as index:
            os.fsync(index.fileno())
        os.replace(staged, destination)
        return count
    finally:
        staged.unlink(missing_ok=True)


@contextmanager
def _open_index(index_path):
    try:
        uri = Path(index_path).resolve().as_uri() + '?mode=ro&immutable=1'
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            if (conn.execute('PRAGMA application_id').fetchone() != (_APPLICATION_ID,) or
                    conn.execute('PRAGMA user_version').fetchone() != (_SCHEMA_VERSION,) or
                    conn.execute('SELECT 1 FROM books LIMIT 1').fetchone() is None):
                raise CatalogUnavailable('Unsupported local ebook catalogue')
            yield conn
    except (OSError, sqlite3.Error, ValueError) as error:
        raise CatalogUnavailable('Could not read the local ebook catalogue') from error


def _book(row):
    source_id, title, author, languages, text_url, downloads = row
    return {'source': 'gutenberg', 'source_id': str(source_id), 'title': title, 'author': author,
            'languages': json.loads(languages), 'text_url': text_url, 'download_count': downloads}


def search(index_path, query, limit=40):
    """Find editions by title and author, ignoring case, accents and punctuation."""
    with _open_index(index_path) as conn:
        key = _search_key(query)
        if not key or limit <= 0:
            return []
        words = tuple(dict.fromkeys(key.split()))
        filters = ' AND '.join('instr(title_key || \' \' || author_key, ?) > 0' for _ in words)
        rows = conn.execute(f'''SELECT id, title, author, languages, text_url, download_count FROM books
            WHERE {filters}
            ORDER BY CASE WHEN title_key = ? THEN 0 WHEN instr(title_key, ?) = 1 THEN 1
                          WHEN instr(title_key, ?) > 0 THEN 2 WHEN instr(author_key, ?) > 0 THEN 3 ELSE 4 END,
                     download_count DESC, title_key, id
            LIMIT ?''', (*words, key, key, key, key, limit))
        results = []
        for row in rows:
            result = _book(row)
            result.pop('text_url')
            results.append(result)
        return results


def get(index_path, source_id):
    """Return metadata and the verified plain-text URL for one edition."""
    with _open_index(index_path) as conn:
        row = conn.execute('SELECT id, title, author, languages, text_url, download_count FROM books WHERE id = ?',
                           (str(source_id),)).fetchone()
        return _book(row) if row is not None else None


def _download_archive(path):
    expired = Event()
    command = ['curl', '-q', '--fail', '--silent', '--noproxy', '*', '--globoff',
               '--proto', '=https', '--connect-timeout', '12', '--max-time', str(_DOWNLOAD_TIMEOUT),
               '--max-filesize', str(_MAX_DOWNLOAD_BYTES), '--', CATALOG_URL]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        def stop_download():
            expired.set()
            if process.poll() is None:
                process.kill()

        watchdog = Timer(_DOWNLOAD_TIMEOUT, stop_download)
        watchdog.daemon = True
        watchdog.start()
        try:
            downloaded = 0
            with path.open('xb') as archive:
                for block in iter(lambda: process.stdout.read(128 * 1024), b''):
                    downloaded += len(block)
                    if downloaded > _MAX_DOWNLOAD_BYTES:
                        raise ValueError('The downloaded catalogue archive is too large')
                    archive.write(block)
            if expired.is_set() or process.wait(timeout=2) != 0:
                raise ValueError('Could not download the official Project Gutenberg catalogue')
        finally:
            watchdog.cancel()
            if process.poll() is None:
                process.kill()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, help='Use an already downloaded Project Gutenberg RDF archive')
    parser.add_argument('--output', type=Path, default=Path('data') / CATALOG_FILENAME)
    args = parser.parse_args(argv)
    try:
        if args.archive is not None:
            count = build_index(args.archive, args.output)
        else:
            with tempfile.TemporaryDirectory(prefix='gutenberg-catalog-') as name:
                archive = Path(name) / 'rdf-files.tar.bz2'
                _download_archive(archive)
                count = build_index(archive, args.output)
    except (OSError, ValueError, tarfile.TarError, sqlite3.Error, ET.ParseError, subprocess.SubprocessError) as error:
        parser.exit(1, f'Catalogue refresh failed: {error}\n')
    print(f'Indexed {count} Project Gutenberg editions in {args.output}')


if __name__ == '__main__':
    main()
