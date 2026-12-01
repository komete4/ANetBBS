"""Admit a queued distribution before opening a network transfer.

Immutable binary and TIC bytes are captured under the file library's
publication lock. Neither sender retains it while waiting on the network.
TIC-originated queue rows need no FileUpload record.
"""
from dataclasses import dataclass
import os
from types import SimpleNamespace
import zlib

from ..models import db, FileArea, HatchQueue
from ..features.file_ingest import _publication_lock, private_upload_path, UploadError


@dataclass(frozen=True)
class HatchSnapshot:
    id: int
    filename: str
    peer_address: str
    binary: bytes
    tic_name: str
    tic_bytes: bytes


def snapshot_hatch(item, our_address):
    """Return an immutable admitted transfer, or None for a stale row.

    Re-read the queue decision after waiting for the binary's lock so a
    cancelled row never picks up new bytes at a reused filename. Already
    admitted transfers can finish with their original immutable bytes.
    """
    try:
        return _read_snapshot(item, our_address)
    except UploadError as error:
        # Senders report OSError per item and continue with the remaining
        # queue. An unresolved crash marker must not bypass that boundary.
        raise OSError('File area requires recovery before queued distribution') from error


def _read_snapshot(item, our_address):
    from .tic import build_tic_text

    expected_path = os.path.realpath(item.binary_path)
    directory = os.path.dirname(expected_path)
    expected_peer = item.peer_address
    with _publication_lock(directory):
        row = db.session.get(HatchQueue, item.id, populate_existing=True)
        if row is None or row.status != 'pending':
            return None
        if (os.path.realpath(row.binary_path) != expected_path
                or row.peer_address != expected_peer):
            return None
        area = db.session.get(FileArea, row.file_area_id, populate_existing=True)
        if area is None or not area.is_active:
            return None
        root = area.storage_path or directory
        # Legacy TIC rows can predate an area's storage_path. Keep those
        # paths usable without allowing quarantine or hidden descendants.
        try:
            within_area = os.path.commonpath((os.path.realpath(root), expected_path)) == os.path.realpath(root)
        except ValueError:
            within_area = False
        if not within_area:
            root = directory
        if (os.path.islink(row.binary_path)
                or private_upload_path(row.binary_path, public_root=root)):
            raise OSError('Queued distribution points to private storage')
        with open(expected_path, 'rb') as source:
            binary = source.read()
        # Capture metadata before network awaits and describe precisely
        # these bytes, including for older TIC bookkeeping.
        manifest = SimpleNamespace(
            filename=row.filename, file_area=area, description=row.description,
            crc32=f'{zlib.crc32(binary) & 0xffffffff:08X}', size_bytes=len(binary),
            peer_address=row.peer_address, seenby=row.seenby, path=row.path)
        try:
            tic_bytes = build_tic_text(manifest, our_address).encode('cp437', errors='replace')
        except (ValueError, TypeError, AttributeError) as error:
            raise OSError('Queued TIC metadata is invalid') from error
        return HatchSnapshot(row.id, row.filename, row.peer_address, binary,
                             row.filename.rsplit('.', 1)[0] + '.tic', tic_bytes)
