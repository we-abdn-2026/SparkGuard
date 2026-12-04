"""Per-database content-addressed PNG attachments and strict dual-format hydration."""

import base64
from contextlib import contextmanager
from dataclasses import dataclass
import errno
import hashlib
import os
from pathlib import Path
import sqlite3
import stat
import struct
import threading
from typing import Any
import uuid
import zlib

PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
MAX_ATTACHMENT_BYTES = 64 * 1024 * 1024
HEX_DIGITS = frozenset('0123456789abcdef')
REFERENCE_KEYS = frozenset({'storage', 'version', 'sha256', 'bytes', 'media_type'})


class EvidenceAttachmentError(sqlite3.DatabaseError):
    """Raised when an externalized image attachment or reference is missing or invalid.

    Inherits from sqlite3.DatabaseError rather than ValueError so incident lookup
    paths never misclassify broken evidence storage as HTTP 404 Not Found.
    """


@dataclass(frozen=True)
class AttachmentReference:
    sha256: str
    byte_count: int
    version: int = 1
    storage: str = 'sha256'
    media_type: str = 'image/png'

    def to_payload(self) -> dict[str, Any]:
        return {
            'storage': self.storage,
            'version': self.version,
            'sha256': self.sha256,
            'bytes': self.byte_count,
            'media_type': self.media_type,
        }


class AttachmentLifecycleLock:
    """Per-database readers-writer lock guarding blob reads/writes vs post-commit GC."""

    def __init__(self) -> None:
        self._cond = threading.Condition(threading.Lock())
        self._readers_by_thread: dict[int, int] = {}
        self._writer_thread: int | None = None
        self._waiting_writers = 0

    @contextmanager
    def shared(self):
        tid = threading.get_ident()
        with self._cond:
            if self._writer_thread == tid:
                yield
                return
            existing = self._readers_by_thread.get(tid, 0)
            if existing > 0:
                self._readers_by_thread[tid] = existing + 1
            else:
                while self._writer_thread is not None or self._waiting_writers > 0:
                    self._cond.wait()
                self._readers_by_thread[tid] = 1
        try:
            yield
        finally:
            with self._cond:
                remaining = self._readers_by_thread[tid] - 1
                if remaining <= 0:
                    del self._readers_by_thread[tid]
                    if not self._readers_by_thread:
                        self._cond.notify_all()
                else:
                    self._readers_by_thread[tid] = remaining

    @contextmanager
    def exclusive(self, *, blocking: bool = True):
        tid = threading.get_ident()
        with self._cond:
            if self._writer_thread == tid:
                yield True
                return
            if tid in self._readers_by_thread:
                raise RuntimeError('禁止在持有附件共享读保护时升级为独占清理锁')
            if not blocking and (self._writer_thread is not None or self._readers_by_thread):
                yield False
                return
            self._waiting_writers += 1
            try:
                while self._writer_thread is not None or self._readers_by_thread:
                    self._cond.wait()
                self._writer_thread = tid
            finally:
                self._waiting_writers -= 1
        try:
            yield True
        finally:
            with self._cond:
                self._writer_thread = None
                self._cond.notify_all()


_REGISTRY_LOCK = threading.Lock()
_LIFECYCLE_LOCKS: dict[Path, AttachmentLifecycleLock] = {}


def _canonical_database_key(database_path: Path) -> Path:
    raw = Path(database_path)
    return raw.parent.resolve(strict=False) / raw.name


def lifecycle_lock_for(database_path: Path) -> AttachmentLifecycleLock:
    key = _canonical_database_key(database_path)
    with _REGISTRY_LOCK:
        lock = _LIFECYCLE_LOCKS.get(key)
        if lock is None:
            lock = AttachmentLifecycleLock()
            _LIFECYCLE_LOCKS[key] = lock
        return lock


def attachment_root_for(database_path: Path) -> Path:
    raw = Path(database_path)
    if _is_link(raw):
        raise EvidenceAttachmentError(f'证据数据库路径包含符号链接，拒绝访问：{raw.name}')
    parent = raw.parent.resolve(strict=False)
    return parent / f'{raw.name}-attachments'


def _is_link(path: Path) -> bool:
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return False
    return bool(stat.S_ISLNK(mode) or getattr(path, 'is_junction', lambda: False)())


def verify_png_bytes(data: bytes) -> None:
    if not isinstance(data, (bytes, bytearray)):
        raise EvidenceAttachmentError('证据图像附件内容必须是字节序列')
    size = len(data)
    if size <= len(PNG_SIGNATURE) or size > MAX_ATTACHMENT_BYTES:
        raise EvidenceAttachmentError(f'证据图像附件字节长度非法：{size}')
    if memoryview(data)[:8] != PNG_SIGNATURE:
        raise EvidenceAttachmentError('证据图像附件缺少有效 PNG 文件头')

    offset = 8
    first_chunk = True
    seen_idat = False
    seen_iend = False
    view = memoryview(data)

    while offset < size:
        if seen_iend or offset + 8 > size:
            raise EvidenceAttachmentError('证据图像附件 PNG 数据块边界损坏')
        length = struct.unpack_from('>I', view, offset)[0]
        chunk_type = bytes(view[offset + 4: offset + 8])
        end_data = offset + 8 + length
        if end_data + 4 > size:
            raise EvidenceAttachmentError('证据图像附件 PNG 数据块截断')
        chunk_With_type = view[offset + 4: end_data]
        expected_crc = struct.unpack_from('>I', view, end_data)[0]
        actual_crc = zlib.crc32(chunk_With_type) & 0xFFFFFFFF
        if actual_crc != expected_crc:
            raise EvidenceAttachmentError('证据图像附件 PNG CRC 校验失败')

        if first_chunk:
            if chunk_type != b'IHDR' or length != 13:
                raise EvidenceAttachmentError('证据图像附件缺少合法 IHDR 头')
            width, height = struct.unpack_from('>II', view, offset + 8)
            if width <= 0 or height <= 0:
                raise EvidenceAttachmentError('证据图像附件 PNG 尺寸非法')
            first_chunk = False
        elif chunk_type == b'IDAT':
            if length > 0:
                seen_idat = True
        elif chunk_type == b'IEND':
            if length != 0:
                raise EvidenceAttachmentError('证据图像附件 IEND 块长度非法')
            seen_iend = True

        offset = end_data + 4

    if not seen_idat or not seen_iend or offset != size:
        raise EvidenceAttachmentError('证据图像附件 PNG 结构不完整')


def parse_attachment_reference(value: Any, *, slot: str = '') -> AttachmentReference:
    label = f' ({slot})' if slot else ''
    if not isinstance(value, dict):
        raise EvidenceAttachmentError(f'证据图像附件引用格式无效{label}')
    if set(value.keys()) != REFERENCE_KEYS:
        raise EvidenceAttachmentError(f'证据图像附件引用字段集合不受支持{label}')
    storage = value.get('storage')
    version = value.get('version')
    sha256 = value.get('sha256')
    byte_count = value.get('bytes')
    media_type = value.get('media_type')
    if storage != 'sha256' or type(version) is not int or version != 1:
        raise EvidenceAttachmentError(f'不受支持的证据附件存储协议或版本{label}')
    if (
        not isinstance(sha256, str)
        or len(sha256) != 64
        or any(ch not in HEX_DIGITS for ch in sha256)
    ):
        raise EvidenceAttachmentError(f'证据附件 SHA-256 摘要格式无效{label}')
    if type(byte_count) is not int or byte_count <= 0 or byte_count > MAX_ATTACHMENT_BYTES:
        raise EvidenceAttachmentError(f'证据附件字节数无效{label}')
    if media_type != 'image/png':
        raise EvidenceAttachmentError(f'不受支持的证据附件媒体类型{label}')
    return AttachmentReference(
        sha256=sha256,
        byte_count=byte_count,
        version=1,
        storage='sha256',
        media_type='image/png',
    )


def _fsync_directory(path: Path) -> None:
    if os.name == 'nt':
        return
    flags = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | getattr(os, 'O_NOFOLLOW', 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class AttachmentStore:
    """Isolated `<db.name>-attachments/sha256/<ab>/<sha256>.png` store for one SQLite DB."""

    def __init__(self, database_path: Path) -> None:
        self.database_path = Path(database_path)
        self.lifecycle = lifecycle_lock_for(self.database_path)

    @property
    def root(self) -> Path:
        return attachment_root_for(self.database_path)

    def blob_path(self, sha256: str) -> Path:
        if not isinstance(sha256, str) or len(sha256) != 64 or any(c not in HEX_DIGITS for c in sha256):
            raise EvidenceAttachmentError('证据附件摘要格式无效')
        return self.root / 'sha256' / sha256[:2] / f'{sha256}.png'

    def _assert_no_links_to_blob(self, root: Path, sha256: str) -> None:
        if _is_link(self.database_path):
            raise EvidenceAttachmentError(f'证据数据库路径包含符号链接：{self.database_path.name}')
        chain = (
            root,
            root / 'sha256',
            root / 'sha256' / sha256[:2],
            root / 'sha256' / sha256[:2] / f'{sha256}.png',
        )
        for node in chain:
            if _is_link(node):
                raise EvidenceAttachmentError(f'证据附件路径包含符号链接，拒绝访问：{node.name}')

    def _open_verified_fd(self, sha256: str) -> int:
        root = self.root
        self._assert_no_links_to_blob(root, sha256)
        supports_dir_fd = hasattr(os, 'O_NOFOLLOW') and (os.open in os.supports_dir_fd)
        if not supports_dir_fd:
            target = root / 'sha256' / sha256[:2] / f'{sha256}.png'
            try:
                st = target.lstat()
            except FileNotFoundError as exc:
                raise EvidenceAttachmentError(f'证据图像附件缺失：{sha256}') from exc
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                raise EvidenceAttachmentError(f'证据图像附件不是受管普通文件：{sha256}')
            return os.open(target, os.O_RDONLY | getattr(os, 'O_BINARY', 0))

        dir_flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_DIRECTORY', 0)
        file_flags = os.O_RDONLY | os.O_NOFOLLOW
        try:
            parent_fd = os.open(root.parent, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
        except FileNotFoundError as exc:
            raise EvidenceAttachmentError(f'证据图像附件缺失：{sha256}') from exc
        except OSError as exc:
            raise EvidenceAttachmentError(f'无法打开证据附件父目录：{exc}') from exc

        try:
            for part in (root.name, 'sha256', sha256[:2]):
                try:
                    next_fd = os.open(part, dir_flags, dir_fd=parent_fd)
                except FileNotFoundError as exc:
                    raise EvidenceAttachmentError(f'证据图像附件缺失：{sha256}') from exc
                except OSError as exc:
                    if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.EINVAL):
                        raise EvidenceAttachmentError(f'证据附件目录包含符号链接或非法节点：{part}') from exc
                    raise EvidenceAttachmentError(f'无法读取证据附件目录：{exc}') from exc
                os.close(parent_fd)
                parent_fd = next_fd

            try:
                file_fd = os.open(f'{sha256}.png', file_flags, dir_fd=parent_fd)
            except FileNotFoundError as exc:
                raise EvidenceAttachmentError(f'证据图像附件缺失：{sha256}') from exc
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.EISDIR, errno.EINVAL):
                    raise EvidenceAttachmentError(f'证据附件文件是符号链接或非法节点：{sha256}') from exc
                raise EvidenceAttachmentError(f'无法读取证据图像附件：{exc}') from exc
        finally:
            os.close(parent_fd)

        try:
            st = os.fstat(file_fd)
            if not stat.S_ISREG(st.st_mode):
                raise EvidenceAttachmentError(f'证据图像附件不是普通文件：{sha256}')
        except BaseException:
            os.close(file_fd)
            raise
        return file_fd

    def read_png_bytes(self, reference: AttachmentReference | dict[str, Any], *, slot: str = '') -> bytes:
        ref = (
            reference
            if isinstance(reference, AttachmentReference)
            else parse_attachment_reference(reference, slot=slot)
        )
        with self.lifecycle.shared():
            fd = self._open_verified_fd(ref.sha256)
            with os.fdopen(fd, 'rb') as stream:
                data = stream.read(ref.byte_count + 1)
        if len(data) != ref.byte_count:
            raise EvidenceAttachmentError(
                f'证据图像附件字节长度不匹配（期望 {ref.byte_count}，实际 {len(data)}）：{ref.sha256}'
            )
        actual_digest = hashlib.sha256(data).hexdigest()
        if actual_digest != ref.sha256:
            raise EvidenceAttachmentError(f'证据图像附件 SHA-256 校验失败：{ref.sha256}')
        verify_png_bytes(data)
        return data

    def _ensure_bucket_directory(self, sha256: str) -> Path:
        root = self.root
        self._assert_no_links_to_blob(root, sha256)
        root.parent.mkdir(parents=True, exist_ok=True)
        created_dirs: list[Path] = []
        for directory in (root, root / 'sha256', root / 'sha256' / sha256[:2]):
            if _is_link(directory):
                raise EvidenceAttachmentError(f'证据附件目录不能是符号链接：{directory.name}')
            if directory.exists():
                if not directory.is_dir():
                    raise EvidenceAttachmentError(f'证据附件路径不是目录：{directory.name}')
            else:
                directory.mkdir(exist_ok=True)
                created_dirs.append(directory)
            if _is_link(directory):
                raise EvidenceAttachmentError(f'证据附件目录不能是符号链接：{directory.name}')
        for created in created_dirs:
            _fsync_directory(created.parent)
        return root / 'sha256' / sha256[:2]

    def put_png_bytes(self, data: bytes) -> AttachmentReference:
        raw = bytes(data)
        verify_png_bytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
        ref = AttachmentReference(sha256=digest, byte_count=len(raw))

        with self.lifecycle.shared():
            bucket = self._ensure_bucket_directory(digest)
            target = bucket / f'{digest}.png'
            if _is_link(target):
                raise EvidenceAttachmentError(f'目标附件路径包含符号链接：{digest}')
            if target.exists():
                # Never overwrite an existing content-addressed file; re-verify its bytes.
                self.read_png_bytes(ref)
                return ref

            temp_path = bucket / f'.tmp-{uuid.uuid4().hex}.part'
            flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
            fd = os.open(temp_path, flags, 0o600)
            try:
                with os.fdopen(fd, 'wb') as writer:
                    writer.write(raw)
                    writer.flush()
                    os.fsync(writer.fileno())
                try:
                    os.link(temp_path, target)
                except FileExistsError:
                    # Another writer published the same digest concurrently; verify before reuse.
                    pass
                except (AttributeError, NotImplementedError, OSError) as exc:
                    if isinstance(exc, OSError) and exc.errno not in (errno.ENOSYS, errno.EPERM, errno.EXDEV):
                        raise EvidenceAttachmentError(f'发布证据图像附件失败：{exc}') from exc
                    if target.exists():
                        pass
                    else:
                        os.replace(temp_path, target)
                _fsync_directory(bucket)
            finally:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass

            self.read_png_bytes(ref)
            return ref

    def hydrate_event(self, event: dict[str, Any]) -> dict[str, Any]:
        if event.get('kind') != 'incident':
            return event
        payload = event.get('payload')
        if not isinstance(payload, dict) or 'images' not in payload or payload['images'] is None:
            return event
        images = payload['images']
        if not isinstance(images, dict):
            raise EvidenceAttachmentError('事件图像字段格式无效')

        needs_hydration = any(not (val is None or isinstance(val, str)) for val in images.values())
        if not needs_hydration:
            return event

        hydrated_images: dict[str, str | None] = {}
        with self.lifecycle.shared():
            for slot, item in images.items():
                if not isinstance(slot, str) or not slot:
                    raise EvidenceAttachmentError('事件图像槽位名称无效')
                if item is None or isinstance(item, str):
                    hydrated_images[slot] = item
                else:
                    png_bytes = self.read_png_bytes(item, slot=slot)
                    hydrated_images[slot] = base64.b64encode(png_bytes).decode('ascii')

        return {
            **event,
            'payload': {
                **payload,
                'images': hydrated_images,
            },
        }
