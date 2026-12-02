# $Id$
# Copyright: This module has been placed in the public domain.

"""
Verified-input mode for programmatic Docutils publishing.

When the ``verified_inputs`` runtime setting is set to a tuple
``(root, hashes, max_bytes)``, the ``include`` directive (normal,
literal and code inclusion) and the ``csv-table`` directive's
``:file:`` option may only read files which

* are addressed by a path relative to the file containing the
  directive,
* normalize to a path inside the trusted directory ``root``,
* are listed in ``hashes`` under their normalized root-relative
  POSIX path,
* are regular, non-symlink files,
* have a lowercase SHA-256 hex digest matching ``hashes``, and
* fit into the per-publish byte budget ``max_bytes`` (each canonical
  path is charged once by its complete raw byte count).

The manifest and the per-round state (charged bytes, hash-verified
bytes cache, first-use order) are fixed when a publish starts.  A new
guard is created for every publish, so bytes verified in one round are
never reused in a later round.

On a successful publish, :func:`finish_round` adds the actually used
canonical paths (in first-use order, deduplicated) to the caller's
existing :class:`~docutils.utils.DependencyList`.  While the round is
running, directive dependency recordings go to a private list, so the
caller's ``DependencyList`` (and any file output attached to it) is
left untouched if the publish fails.
"""

from __future__ import annotations

import hashlib
import os
import posixpath
import re
import stat
from collections.abc import Mapping
from typing import Any

from docutils.utils import DependencyList

__docformat__ = 'reStructuredText'

_HASH_RE = re.compile(r'^[0-9a-f]{64}$')
"""Lowercase SHA-256 hexadecimal digest (64 characters)."""

_READ_CHUNK = 1 << 16


def _invalid(message: str) -> ValueError:
    return ValueError(f'verified_inputs: {message}')


def validate_root(root: Any) -> str:
    """Validate and return the absolute trusted root directory path."""
    if not isinstance(root, (str, os.PathLike)):
        raise _invalid('root must be an absolute path string or path-like')
    root_path = os.fspath(root)
    if isinstance(root_path, bytes):
        root_path = os.fsdecode(root_path)
    if not os.path.isabs(root_path):
        raise _invalid(f'root must be an absolute path, got {root_path!r}')
    if not os.path.isdir(root_path):
        raise _invalid(f'root directory does not exist: {root_path!r}')
    return root_path


def validate_max_bytes(max_bytes: Any) -> int:
    """Validate the non-negative integer byte budget."""
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int):
        raise _invalid('max_bytes must be a non-negative integer')
    if max_bytes < 0:
        raise _invalid(f'max_bytes must be non-negative, got {max_bytes}')
    return max_bytes


def normalize_manifest_key(key: Any) -> str:
    """Return the normalized root-relative POSIX key for a manifest entry."""
    if not isinstance(key, str) or not key:
        raise _invalid('hash keys must be non-empty root-relative POSIX paths')
    if '\x00' in key:
        raise _invalid(f'invalid manifest key {key!r}: NUL character')
    if key.startswith('/'):
        raise _invalid(f'manifest key must be root-relative, got {key!r}')
    normalized = posixpath.normpath(key)
    if (normalized in ('', '.') or normalized == '..'
            or normalized.startswith('../') or normalized.startswith('/')):
        raise _invalid(f'manifest key {key!r} escapes the root directory')
    return normalized


def validate_hash(value: Any, key: str) -> str:
    """Validate a lowercase SHA-256 hex digest."""
    if not isinstance(value, str) or not _HASH_RE.fullmatch(value):
        raise _invalid(
            f'hash for {key!r} must be a lowercase 64-character '
            'SHA-256 hexadecimal string')
    return value


class VerifiedInputGuard:
    """Fixed manifest and per-round accounting for one publish."""

    def __init__(self, spec: Any) -> None:
        try:
            root, hashes, max_bytes = spec
        except (TypeError, ValueError) as exc:
            raise _invalid(
                'settings value must be a (root, hashes, max_bytes) tuple'
            ) from exc
        self.root = validate_root(root)
        self.max_bytes = validate_max_bytes(max_bytes)
        if not isinstance(hashes, Mapping):
            raise _invalid('hashes must be a mapping of POSIX paths to '
                           'SHA-256 digests')
        # Freeze this round's manifest: copy and normalize every entry now.
        self.manifest: dict[str, str] = {}
        for raw_key, digest in hashes.items():
            key = normalize_manifest_key(raw_key)
            self.manifest[key] = validate_hash(digest, key)
        self._total_bytes = 0
        """Sum of the complete raw byte sizes of charged canonical paths."""
        self._cache: dict[str, bytes] = {}
        """Hash-verified raw bytes for canonical paths already used."""
        self._used: list[str] = []
        """Canonical paths in first-use order, deduplicated."""
        self.external_dependencies: DependencyList | None = None
        """The caller's DependencyList, committed only on success."""

    @property
    def used_paths(self) -> tuple[str, ...]:
        """Canonical root-relative paths used this round, first-use order."""
        return tuple(self._used)

    def base_key(self, containing_source: Any) -> str:
        """Return the root-relative POSIX directory containing a directive.

        `containing_source` is the source label of the directive's first
        line: the absolute ``main`` path for the main document, or the
        canonical root-relative key inserted for a verified include.
        """
        if not containing_source:
            return ''
        if isinstance(containing_source, bytes):
            containing_source = os.fsdecode(containing_source)
        if os.path.isabs(containing_source):
            relative = os.path.relpath(containing_source, self.root)
            relative_posix = relative.replace(os.sep, '/')
            if (relative_posix == '..'
                    or relative_posix.startswith('../')
                    or relative_posix.startswith('/')):
                raise _invalid(
                    f'directive source {containing_source!r} is outside '
                    'the trusted root')
            return posixpath.dirname(relative_posix)
        normalized = posixpath.normpath(containing_source)
        if normalized == '..' or normalized.startswith('../'):
            raise _invalid(
                f'directive source {containing_source!r} escapes the root')
        return posixpath.dirname(normalized)

    def resolve(self, containing_source: Any,
                argument: Any) -> tuple[str, str, str]:
        """Resolve a directive path argument to ``(key, full_path, hash)``.

        The argument is interpreted relative to the file containing the
        directive.  The normalized result must stay inside ``root`` and
        must be present in the frozen manifest.  Absolute paths and
        angle-bracket standard includes are rejected.
        """
        if not isinstance(argument, str) or not argument:
            raise _invalid('include/csv file path must be a non-empty string')
        if '\x00' in argument:
            raise _invalid(f'invalid path {argument!r}: NUL character')
        if argument.startswith('<'):
            raise _invalid(
                'angle-bracket standard includes (``include <...>``) are '
                'not allowed in verified_inputs mode')
        if argument.startswith('/') or os.path.isabs(argument):
            raise _invalid(
                f'absolute paths are not allowed in verified_inputs mode: '
                f'{argument!r}')
        base = self.base_key(containing_source)
        if base:
            key = posixpath.normpath(posixpath.join(base, argument))
        else:
            key = posixpath.normpath(argument)
        if (key == '..' or key.startswith('../')
                or key.startswith('/') or key in ('', '.')):
            raise _invalid(
                f'path {argument!r} resolves outside the trusted root '
                f'(normalized {key!r})')
        digest = self.manifest.get(key)
        if digest is None:
            raise _invalid(
                f'path {key!r} is not listed in the verified input manifest')
        full_path = os.path.join(self.root, *key.split('/'))
        return key, full_path, digest

    def _check_path_components(self, key: str) -> None:
        """Reject symlinks and non-regular files in the root-relative path.

        Every component is checked with ``lstat`` so that symlinked
        directories are refused and opening a FIFO/device cannot block.
        """
        current = self.root
        final_mode = 0
        for part in key.split('/'):
            current = os.path.join(current, part)
            try:
                final_mode = os.lstat(current).st_mode
            except OSError as exc:
                raise _invalid(
                    f'cannot stat verified input {key!r}: {exc}') from exc
            if stat.S_ISLNK(final_mode):
                raise _invalid(
                    f'symbolic links are not allowed for verified input '
                    f'{key!r}')
        if not stat.S_ISREG(final_mode):
            raise _invalid(
                f'verified input {key!r} is not a regular file')

    def read_verified(self, key: str, full_path: str,
                      digest: str) -> bytes:
        """Read, quota-check and SHA-256-verify one canonical path.

        A path already used this round returns the bytes verified
        earlier; each canonical path is charged exactly once.

        For a new path the read is capped at ``remaining_bytes + 1``:
        when the complete file would exceed the budget, at most one
        byte beyond the remaining quota is read before aborting.
        """
        if key in self._cache:
            return self._cache[key]

        self._check_path_components(key)
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
        fd = -1
        try:
            try:
                fd = os.open(full_path, flags)
            except OSError as exc:
                raise _invalid(
                    f'cannot open verified input {key!r}: {exc}') from exc
            try:
                file_mode = os.fstat(fd).st_mode
                file_size = os.fstat(fd).st_size
            except OSError as exc:
                raise _invalid(
                    f'cannot stat verified input {key!r}: {exc}') from exc
            if not stat.S_ISREG(file_mode):
                raise _invalid(
                    f'verified input {key!r} is not a regular file')
            remaining = self.max_bytes - self._total_bytes
            read_cap = remaining + 1
            data = bytearray()
            while len(data) < read_cap:
                try:
                    chunk = os.read(fd, min(_READ_CHUNK,
                                            read_cap - len(data)))
                except OSError as exc:
                    raise _invalid(
                        f'cannot read verified input {key!r}: {exc}') from exc
                if not chunk:
                    break
                data.extend(chunk)
            raw = bytes(data)
            if len(raw) == read_cap and file_size >= read_cap:
                raise _invalid(
                    f'verified input {key!r} would exceed the byte budget: '
                    f'file is {file_size} bytes but only {remaining} '
                    'bytes remain of the max_bytes limit')
        finally:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass

        actual_digest = hashlib.sha256(raw).hexdigest()
        if actual_digest != digest:
            raise _invalid(
                f'SHA-256 digest mismatch for verified input {key!r}: '
                f'expected {digest}, got {actual_digest}')

        # Count the complete file's raw bytes exactly once per canonical key.
        self._total_bytes += len(raw)
        self._cache[key] = raw
        self._used.append(key)
        return raw

    def load(self, containing_source: Any, argument: Any) -> tuple[str, bytes]:
        """Resolve and verify a directive path; return ``(key, bytes)``."""
        key, full_path, digest = self.resolve(containing_source, argument)
        raw = self.read_verified(key, full_path, digest)
        return key, raw


def guard_for(settings: Any) -> VerifiedInputGuard | None:
    """Return the active round guard for `settings`, if any."""
    return getattr(settings, '_verified_input_guard', None)


def begin_round(settings: Any) -> VerifiedInputGuard | None:
    """Fix this publish's manifest and isolate dependency recording.

    Called at the start of every :class:`docutils.core.Publisher` run.
    Returns ``None`` (legacy behaviour) when no ``verified_inputs``
    setting is supplied.  Invalid parameters raise ``ValueError``.
    """
    spec = getattr(settings, 'verified_inputs', None)
    if spec is None:
        return None
    guard = VerifiedInputGuard(spec)
    # Prefer the recorder remembered from a previous round on the same
    # settings object (e.g. a failed round); otherwise take the one
    # currently configured (the caller's ``record_dependencies``).
    external = getattr(settings, '_verified_input_external', None)
    if not isinstance(external, DependencyList):
        external = getattr(settings, 'record_dependencies', None)
    if not isinstance(external, DependencyList):
        external = DependencyList()
    settings._verified_input_external = external
    guard.external_dependencies = external
    # Directives and writers record into a private list for this round;
    # the caller's DependencyList is only updated on success.
    settings.record_dependencies = DependencyList()
    settings._verified_input_guard = guard
    return guard


def finish_round(settings: Any, guard: VerifiedInputGuard) -> None:
    """Commit the round's used root-relative paths to the caller's deps."""
    external = guard.external_dependencies or DependencyList()
    settings.record_dependencies = external
    settings._verified_input_guard = None
    # DependencyList.add() deduplicates against the existing list and
    # preserves first-use order; it also appends to its output file.
    external.add(*guard.used_paths)


def decode_verified(raw: bytes,
                    encoding: str | None = 'utf-8',
                    error_handler: str | None = 'strict') -> str:
    """Decode hash-verified raw bytes using the directive's encoding.

    Newlines are normalized like Python text-mode input (universal
    newlines), matching ``docutils.io.FileInput`` opened in ``'r'``
    mode.  Only the already verified `raw` bytes are decoded.
    """
    try:
        if encoding:
            text = raw.decode(encoding, error_handler or 'strict')
        else:
            text = raw.decode('utf-8', error_handler or 'strict')
    except (UnicodeError, LookupError) as exc:
        raise ValueError(f'cannot decode verified input: {exc}') from exc
    return text.replace('\r\n', '\n').replace('\r', '\n')
