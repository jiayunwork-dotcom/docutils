#! /usr/bin/env python3

# Copyright: This module has been placed in the public domain.

"""
Tests for the ``verified_inputs`` setting of
``docutils.core.publish_doctree()``.

The verified-input mode restricts ``include`` (normal, literal and
code inclusion) and ``csv-table`` ``:file:`` expansion to files that
are inside the trusted root, listed in the per-round SHA-256 manifest,
regular non-symlink files and within the byte budget.

These tests reuse the repository's existing include and CSV fixtures
(``test/data/include.rst``, ``test/data/csv_data.txt``,
``test/data/csv_dep.rst`` and the recursive include chain under
``test/test_parsers/test_rst/test_directives/``).
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

if __name__ == '__main__':
    # prepend the "docutils root" to the Python library path
    # so we import the local `docutils` package.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import docutils.core  # NoQA: E402
import docutils.nodes  # NoQA: E402
import docutils.utils  # NoQA: E402
import docutils.verified_inputs as verified_inputs  # NoQA: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = REPO_ROOT / 'test'
DATA_ROOT = TEST_ROOT / 'data'
DIRECTIVE_FIXTURES = (TEST_ROOT / 'test_parsers' / 'test_rst'
                      / 'test_directives')

INCLUDE_FIXTURE = DATA_ROOT / 'include.rst'
CSV_FIXTURE = DATA_ROOT / 'csv_data.txt'
CSV_MAIN_FIXTURE = DATA_ROOT / 'csv_dep.rst'

# Recursive include chain used by test_include.py:
# main -> include3 -> includes/include4 -> include5 -> more/include6
#       -> ../sibling/include7.rst
# and includes/include4 has a csv-table reading sibling/include7.rst.
CHAIN_FIXTURES = [
    'include3.rst',
    'includes/include4.rst',
    'includes/include5.rst',
    'includes/more/include6.rst',
    'includes/sibling/include7.rst',
]


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def table_cell_texts(document: docutils.nodes.document) -> list[list[str]]:
    """Return the text of every table's rows/cells in `document`."""
    tables = list(document.traverse(docutils.nodes.table))
    result = []
    for table in tables:
        rows = []
        for row in table.traverse(docutils.nodes.row):
            rows.append([cell.astext()
                         for cell in row.traverse(docutils.nodes.entry)])
        result.append(rows)
    return result


class VerifiedInputsTestCase(unittest.TestCase):

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix='verified-inputs-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / 'root'
        self.root.mkdir()

    # -- helpers -------------------------------------------------------

    def write_file(self, rel: str, data: bytes = b'',
                   text: str | None = None) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if text is not None:
            data = text.encode('utf-8')
        path.write_bytes(data)
        return path

    def copy_fixture(self, source: Path, rel: str | None = None) -> Path:
        destination = self.root / (rel or source.name)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        return destination

    def manifest(self, *rels: str) -> dict[str, str]:
        return {rel: sha256_hex((self.root / rel).read_bytes())
                for rel in rels}

    def publish(self,
                source: str,
                hashes: dict[str, str],
                max_bytes: int = 10_000_000,
                deps: docutils.utils.DependencyList | None = None,
                root: Path | str | None = None,
                source_path: str | Path | None = None,
                **overrides):
        if deps is None:
            deps = docutils.utils.DependencyList()
        root = self.root if root is None else Path(root)
        settings = {
            '_disable_config': True,
            'verified_inputs': (str(root), hashes, max_bytes),
            'record_dependencies': deps,
        }
        settings.update(overrides)
        if source_path is None:
            source_path = root / 'main.rst'
        document = docutils.core.publish_doctree(
            source, source_path=str(source_path),
            settings_overrides=settings)
        return document, deps

    def expect_value_error(self,
                           source: str,
                           hashes: dict[str, str],
                           max_bytes: int = 10_000_000,
                           deps: docutils.utils.DependencyList | None = None,
                           root: Path | str | None = None,
                           source_path: str | Path | None = None,
                           **overrides):
        if deps is None:
            deps = docutils.utils.DependencyList()
        root = self.root if root is None else Path(root)
        settings = {
            '_disable_config': True,
            'verified_inputs': (str(root), hashes, max_bytes),
            'record_dependencies': deps,
        }
        settings.update(overrides)
        if source_path is None:
            source_path = root / 'main.rst'
        with self.assertRaises(ValueError) as context:
            docutils.core.publish_doctree(
                source, source_path=str(source_path),
                settings_overrides=settings)
        return context.exception, deps


class HappyPathTests(VerifiedInputsTestCase):

    def test_task_api_shape(self) -> None:
        # The exact call shape from the task specification.
        self.copy_fixture(INCLUDE_FIXTURE)
        self.copy_fixture(CSV_FIXTURE)
        main = (
            'Verified main\n'
            '=============\n\n'
            '.. include:: include.rst\n\n'
            '.. csv-table::\n'
            '   :file: csv_data.txt\n')
        main_path = self.root / 'main.rst'
        main_path.write_text(main, encoding='utf-8')
        hashes = self.manifest('include.rst', 'csv_data.txt')
        deps = docutils.utils.DependencyList()

        document = docutils.core.publish_doctree(
            main, source_path=str(main_path),
            settings_overrides={
                '_disable_config': True,
                'verified_inputs': (str(self.root), hashes, 1_000_000),
                'record_dependencies': deps,
            })

        self.assertIsInstance(document, docutils.nodes.document)
        self.assertIn('Some include text.', document.astext())
        self.assertIn('foo', document.astext())
        self.assertIn('bar', document.astext())
        # First-use order, deduplicated; canonical root-relative POSIX keys.
        self.assertEqual(deps.list, ['include.rst', 'csv_data.txt'])

    def test_normal_literal_and_code_includes_share_one_charge(self) -> None:
        self.copy_fixture(INCLUDE_FIXTURE)
        main = (
            'Normal include:\n\n'
            '.. include:: include.rst\n\n'
            'Literal include:\n\n'
            '.. include:: include.rst\n'
            '   :literal:\n\n'
            'Code include:\n\n'
            '.. include:: include.rst\n'
            '   :code: text\n')
        document, deps = self.publish(
            main, self.manifest('include.rst'),
            max_bytes=len(INCLUDE_FIXTURE.read_bytes()))
        text = document.astext()
        self.assertEqual(text.count('Some include text.'), 3)
        literal_blocks = list(document.traverse(docutils.nodes.literal_block))
        self.assertEqual(len(literal_blocks), 2)
        for block in literal_blocks:
            self.assertIn('Some include text.', block.astext())
        classes = [' '.join(node['classes']) for node in literal_blocks]
        self.assertTrue(any('code' in entry.split() for entry in classes),
                        classes)
        # Used three times via three directive forms, but counted once.
        self.assertEqual(deps.list, ['include.rst'])

    def test_repo_include_and_csv_fixtures_as_trusted_root(self) -> None:
        # Point root at the repository's test/data directory and replay
        # the existing csv_dep.rst fixture content unchanged.
        include_hash = sha256_hex(INCLUDE_FIXTURE.read_bytes())
        csv_hash = sha256_hex(CSV_FIXTURE.read_bytes())

        document, deps = self.publish(
            CSV_MAIN_FIXTURE.read_text(encoding='utf-8'),
            {'csv_data.txt': csv_hash},
            root=DATA_ROOT,
            source_path=CSV_MAIN_FIXTURE)
        self.assertIn('foo', document.astext())
        self.assertIn('bar', document.astext())
        self.assertEqual(deps.list, ['csv_data.txt'])

        main = '.. include:: include.rst\n'
        document, deps = self.publish(
            main, {'include.rst': include_hash},
            root=DATA_ROOT,
            source_path=DATA_ROOT / 'verified-main.rst')
        self.assertIn('Some include text.', document.astext())
        self.assertEqual(deps.list, ['include.rst'])

    def test_nested_relative_includes_and_nested_csv(self) -> None:
        # Copy the repository's recursive include chain into the trusted
        # root, preserving the directory layout.
        for rel in CHAIN_FIXTURES:
            self.copy_fixture(DIRECTIVE_FIXTURES / rel, rel)
        hashes = self.manifest(*CHAIN_FIXTURES)
        main = 'Chain test\n\n.. include:: include3.rst\n'

        document, deps = self.publish(main, hashes)

        text = document.astext()
        for marker in (
                'In include3.rst',
                'In includes/include4.rst',
                'In includes/include5.rst',
                'In includes/more/include6.rst',
                'In includes/sibling/include7.rst'):
            self.assertIn(marker, text, msg=marker)
        # The csv-table inside includes/include4.rst reads
        # sibling/include7.rst relative to that directive's file; the
        # space delimiter splits its single line into two cells.
        tables = table_cell_texts(document)
        self.assertIn([['In', 'includes/sibling/include7.rst']], tables)
        # First-use order across the include chain and the nested csv;
        # sibling/include7.rst is reached twice (include + csv) but
        # recorded once.
        self.assertEqual(deps.list, CHAIN_FIXTURES)

    def test_encoding_option_decodes_verified_bytes(self) -> None:
        raw = 'café'.encode('latin-1')
        self.write_file('latin.inc', raw)
        main = '.. include:: latin.inc\n   :encoding: latin-1\n'
        document, deps = self.publish(main, {'latin.inc': sha256_hex(raw)})
        self.assertIn('café', document.astext())
        self.assertEqual(deps.list, ['latin.inc'])

    def test_crlf_newlines_normalized_for_literal_include(self) -> None:
        raw = b'line one\r\nline two\r\n'
        self.write_file('crlf.inc', raw)
        main = '.. include:: crlf.inc\n   :literal:\n'
        document, _deps = self.publish(
            main, {'crlf.inc': sha256_hex(raw)})
        blocks = list(document.traverse(docutils.nodes.literal_block))
        self.assertEqual(len(blocks), 1)
        self.assertNotIn('\r', blocks[0].astext())
        self.assertIn('line one\nline two', blocks[0].astext())

    def test_csv_with_quotes_is_parsed_from_verified_bytes(self) -> None:
        csv_bytes = 'name,note\n"a,b","x""y"\n'.encode('utf-8')
        self.write_file('quoted.csv', csv_bytes)
        main = '.. csv-table::\n   :file: quoted.csv\n'
        document, deps = self.publish(
            main, {'quoted.csv': sha256_hex(csv_bytes)})
        self.assertEqual(
            table_cell_texts(document),
            [[['name', 'note'], ['a,b', 'x"y']]])
        self.assertEqual(deps.list, ['quoted.csv'])

    def test_inline_raw_content_remains_allowed(self) -> None:
        main = ('.. raw:: html\n\n'
                '   <p>inline raw content</p>\n')
        document, deps = self.publish(main, {})
        raw_nodes = list(document.traverse(docutils.nodes.raw))
        self.assertEqual(len(raw_nodes), 1)
        self.assertIn('inline raw content', raw_nodes[0].astext())
        self.assertEqual(deps.list, [])


class ParameterValidationTests(VerifiedInputsTestCase):

    def test_invalid_verified_inputs_values_raise_value_error(self) -> None:
        good_hash = 'a' * 64
        bad_specs = [
            ('relative root', ('relative/root', {}, 100)),
            ('missing root', (str(self.tmp / 'no-such-root'), {}, 100)),
            ('root is a file', (str(self.write_file('afile', b'x')), {}, 100)),
            ('hashes is a list',
             (str(self.root), [('a.rst', good_hash)], 100)),
            ('absolute hash key',
             (str(self.root), {'/abs.rst': good_hash}, 100)),
            ('escaping hash key',
             (str(self.root), {'../escape.rst': good_hash}, 100)),
            ('empty hash key', (str(self.root), {'': good_hash}, 100)),
            ('uppercase digest', (str(self.root), {'a.rst': 'A' * 64}, 100)),
            ('short digest', (str(self.root), {'a.rst': '0' * 63}, 100)),
            ('non-hex digest', (str(self.root), {'a.rst': 'z' * 64}, 100)),
            ('negative max_bytes', (str(self.root), {}, -1)),
            ('float max_bytes', (str(self.root), {}, 1.5)),
            ('boolean max_bytes', (str(self.root), {}, True)),
            ('spec is a string', 'not-a-valid-spec'),
            ('spec too short', (str(self.root), {})),
        ]
        main = 'Hello\n'
        for label, spec in bad_specs:
            with self.subTest(label=label):
                deps = docutils.utils.DependencyList()
                with self.assertRaises(ValueError):
                    docutils.core.publish_doctree(
                        main, source_path=str(self.root / 'main.rst'),
                        settings_overrides={
                            '_disable_config': True,
                            'verified_inputs': spec,
                            'record_dependencies': deps})
                # Failed parameter validation must not touch deps.
                self.assertEqual(deps.list, [])


class PathAndDigestRejectionTests(VerifiedInputsTestCase):

    def _deps_with_prior(self) -> docutils.utils.DependencyList:
        deps = docutils.utils.DependencyList()
        deps.add('already-used.rst')
        return deps

    def test_path_not_in_manifest(self) -> None:
        self.write_file('secret.rst', b'secret')
        deps = self._deps_with_prior()
        _error, deps = self.expect_value_error(
            '.. include:: secret.rst\n', {}, deps=deps)
        self.assertEqual(deps.list, ['already-used.rst'])

    def test_digest_mismatch(self) -> None:
        self.write_file('inc.rst', b'actual bytes')
        deps = self._deps_with_prior()
        _error, deps = self.expect_value_error(
            '.. include:: inc.rst\n',
            {'inc.rst': sha256_hex(b'completely different')}, deps=deps)
        self.assertEqual(deps.list, ['already-used.rst'])

    def test_listed_file_does_not_exist(self) -> None:
        deps = self._deps_with_prior()
        _error, deps = self.expect_value_error(
            '.. include:: ghost.rst\n',
            {'ghost.rst': sha256_hex(b'whatever')}, deps=deps)
        self.assertEqual(deps.list, ['already-used.rst'])

    def test_absolute_path_argument_rejected(self) -> None:
        deps = self._deps_with_prior()
        error, deps = self.expect_value_error(
            '.. include:: /etc/hostname\n', {}, deps=deps)
        self.assertIn('absolute', str(error))
        self.assertEqual(deps.list, ['already-used.rst'])

    def test_parent_traversal_argument_rejected(self) -> None:
        deps = self._deps_with_prior()
        error, deps = self.expect_value_error(
            '.. include:: ../../../etc/passwd\n', {}, deps=deps)
        self.assertIn('outside the trusted root', str(error))
        self.assertEqual(deps.list, ['already-used.rst'])

    def test_angle_bracket_standard_include_rejected(self) -> None:
        deps = self._deps_with_prior()
        error, deps = self.expect_value_error(
            '.. include:: <isogrk4.txt>\n', {}, deps=deps)
        self.assertIn('angle-bracket', str(error))
        self.assertEqual(deps.list, ['already-used.rst'])

    def test_include_parser_option_rejected(self) -> None:
        self.write_file('inc.rst', b'content')
        deps = self._deps_with_prior()
        main = ('.. include:: inc.rst\n'
                '   :parser: rst\n')
        error, deps = self.expect_value_error(
            main, {'inc.rst': sha256_hex(b'content')}, deps=deps)
        self.assertIn('"parser"', str(error))
        self.assertEqual(deps.list, ['already-used.rst'])

    def test_raw_file_option_rejected(self) -> None:
        self.write_file('raw.html', b'<p>raw</p>')
        deps = self._deps_with_prior()
        main = ('.. raw:: html\n'
                '   :file: raw.html\n')
        error, deps = self.expect_value_error(
            main, {'raw.html': sha256_hex(b'<p>raw</p>')}, deps=deps)
        self.assertIn('raw', str(error))
        self.assertEqual(deps.list, ['already-used.rst'])

    def test_raw_url_option_rejected_without_network(self) -> None:
        deps = self._deps_with_prior()
        main = ('.. raw:: html\n'
                '   :url: https://example.invalid/raw.html\n')
        _error, deps = self.expect_value_error(main, {}, deps=deps)
        self.assertEqual(deps.list, ['already-used.rst'])

    def test_csv_url_option_rejected(self) -> None:
        deps = self._deps_with_prior()
        main = ('.. csv-table::\n'
                '   :url: https://example.invalid/data.csv\n')
        _error, deps = self.expect_value_error(main, {}, deps=deps)
        self.assertEqual(deps.list, ['already-used.rst'])

    def test_csv_file_digest_mismatch(self) -> None:
        self.write_file('data.csv', b'a,b\n1,2\n')
        deps = self._deps_with_prior()
        main = '.. csv-table::\n   :file: data.csv\n'
        _error, deps = self.expect_value_error(
            main, {'data.csv': '0' * 64}, deps=deps)
        self.assertEqual(deps.list, ['already-used.rst'])

    def test_symlink_to_regular_file_rejected(self) -> None:
        self.write_file('real.rst', b'real content')
        link = self.root / 'link.rst'
        link.symlink_to('real.rst')
        deps = self._deps_with_prior()
        # The manifest even carries the digest of the target bytes;
        # the symlink itself must still be refused.
        hashes = {'link.rst': sha256_hex(b'real content')}
        _error, deps = self.expect_value_error(
            '.. include:: link.rst\n', hashes, deps=deps)
        self.assertEqual(deps.list, ['already-used.rst'])

    def test_symlink_escaping_root_rejected(self) -> None:
        outside = self.tmp / 'outside.txt'
        outside.write_bytes(b'outside secret')
        link = self.root / 'escape-link.rst'
        link.symlink_to('../outside.txt')
        deps = self._deps_with_prior()
        hashes = {'escape-link.rst': sha256_hex(b'outside secret')}
        _error, deps = self.expect_value_error(
            '.. include:: escape-link.rst\n', hashes, deps=deps)
        self.assertEqual(deps.list, ['already-used.rst'])

    def test_symlinked_directory_rejected(self) -> None:
        self.write_file('realdir/inc.rst', b'inside real dir')
        linkdir = self.root / 'linkdir'
        linkdir.symlink_to('realdir', target_is_directory=True)
        deps = self._deps_with_prior()
        hashes = {'linkdir/inc.rst': sha256_hex(b'inside real dir')}
        _error, deps = self.expect_value_error(
            '.. include:: linkdir/inc.rst\n', hashes, deps=deps)
        self.assertEqual(deps.list, ['already-used.rst'])

    def test_directory_as_input_rejected(self) -> None:
        (self.root / 'adir').mkdir()
        deps = self._deps_with_prior()
        hashes = {'adir': 'a' * 64}
        error, deps = self.expect_value_error(
            '.. include:: adir\n', hashes, deps=deps)
        self.assertIn('regular file', str(error))
        self.assertEqual(deps.list, ['already-used.rst'])


class QuotaTests(VerifiedInputsTestCase):

    def test_quota_boundary_total_equal_to_limit(self) -> None:
        self.write_file('a.rst', b'aaa')          # 3 bytes
        self.write_file('b.rst', b'bbbb')         # 4 bytes
        hashes = self.manifest('a.rst', 'b.rst')
        main = '.. include:: a.rst\n.. include:: b.rst\n'

        document, deps = self.publish(main, hashes, max_bytes=7)
        self.assertIn('aaa', document.astext())
        self.assertIn('bbbb', document.astext())
        self.assertEqual(deps.list, ['a.rst', 'b.rst'])

        # One byte over the budget for b (3 charged, 3 remaining, b is 4).
        marker = docutils.utils.DependencyList()
        marker.add('marker.rst')
        _error, marker = self.expect_value_error(
            main, hashes, max_bytes=6, deps=marker)
        self.assertEqual(marker.list, ['marker.rst'])

    def test_each_canonical_path_charged_once(self) -> None:
        raw = b'five!'  # 5 bytes
        self.write_file('x.rst', raw)
        hashes = {'x.rst': sha256_hex(raw)}
        main = (
            '.. include:: x.rst\n\n'
            '.. include:: x.rst\n   :literal:\n\n'
            '.. include:: x.rst\n   :code: text\n')
        # If the file were charged per use, 3 * 5 > 5 and publishing
        # would fail; charging the canonical path once fits exactly.
        document, deps = self.publish(main, hashes, max_bytes=len(raw))
        self.assertEqual(deps.list, ['x.rst'])
        self.assertEqual(document.astext().count('five!'), 3)

    def test_empty_file_fits_zero_budget(self) -> None:
        self.write_file('empty.rst', b'')
        hashes = {'empty.rst': sha256_hex(b'')}
        document, deps = self.publish(
            '.. include:: empty.rst\n', hashes, max_bytes=0)
        self.assertEqual(deps.list, ['empty.rst'])
        self.assertIsInstance(document, docutils.nodes.document)

    def test_quota_counts_raw_bytes_not_decoded_characters(self) -> None:
        raw = 'é'.encode('utf-8')  # 2 raw bytes for one character
        self.write_file('u.rst', raw)
        hashes = {'u.rst': sha256_hex(raw)}
        main = '.. include:: u.rst\n'
        document, deps = self.publish(main, hashes, max_bytes=2)
        self.assertIn('é', document.astext())
        self.assertEqual(deps.list, ['u.rst'])
        self.expect_value_error(main, hashes, max_bytes=1)

    def test_over_quota_read_is_capped_at_remaining_plus_one(self) -> None:
        raw = b'x' * 10
        self.write_file('big.rst', raw)
        guard = verified_inputs.VerifiedInputGuard(
            (str(self.root), {'big.rst': sha256_hex(raw)}, 3))
        real_read = os.read
        bytes_read = 0

        def counting_read(fd: int, count: int) -> bytes:
            nonlocal bytes_read
            chunk = real_read(fd, count)
            bytes_read += len(chunk)
            return chunk

        with mock.patch.object(verified_inputs.os, 'read',
                               side_effect=counting_read):
            with self.assertRaises(ValueError):
                guard.load(str(self.root / 'main.rst'), 'big.rst')
        # 3 bytes remain; the over-quota probe may read at most 3 + 1.
        self.assertLessEqual(bytes_read, 4)


class DependencyCommitTests(VerifiedInputsTestCase):

    def test_deps_accumulates_and_deduplicates_across_rounds(self) -> None:
        self.write_file('a.rst', b'A content\n')
        self.write_file('b.rst', b'B content\n')
        self.write_file('c.rst', b'C content\n')
        hashes = self.manifest('a.rst', 'b.rst', 'c.rst')
        deps = docutils.utils.DependencyList()

        self.publish('.. include:: a.rst\n.. include:: b.rst\n',
                     hashes, deps=deps)
        self.assertEqual(deps.list, ['a.rst', 'b.rst'])

        # Second round is a fresh publish with the same deps object;
        # b.rst is already recorded and must not be duplicated.
        self.publish('.. include:: b.rst\n.. include:: c.rst\n',
                     hashes, deps=deps)
        self.assertEqual(deps.list, ['a.rst', 'b.rst', 'c.rst'])

    def test_failed_round_leaves_deps_list_and_file_unchanged(self) -> None:
        dep_file = self.tmp / 'dependencies.txt'
        deps = docutils.utils.DependencyList(str(dep_file))
        deps.add('previous.rst')
        deps.file.flush()
        before = dep_file.read_text(encoding='utf-8')
        self.assertEqual(before, 'previous.rst\n')

        self.write_file('inc.rst', b'actual')
        bad_hashes = {'inc.rst': '0' * 64}
        self.expect_value_error(
            '.. include:: inc.rst\n', bad_hashes, deps=deps)

        self.assertEqual(deps.list, ['previous.rst'])
        deps.file.flush()
        self.assertEqual(dep_file.read_text(encoding='utf-8'), before)

        # A later successful round commits the new path and appends
        # it to the dependency output file.
        good_hashes = {'inc.rst': sha256_hex(b'actual')}
        _document, deps = self.publish(
            '.. include:: inc.rst\n', good_hashes, deps=deps)
        deps.file.flush()
        self.assertEqual(deps.list, ['previous.rst', 'inc.rst'])
        self.assertEqual(dep_file.read_text(encoding='utf-8'),
                         'previous.rst\ninc.rst\n')
        deps.close()

    def test_without_record_dependencies_override(self) -> None:
        self.write_file('inc.rst', b'no deps object passed')
        hashes = {'inc.rst': sha256_hex(b'no deps object passed')}
        settings = {
            '_disable_config': True,
            'verified_inputs': (str(self.root), hashes, 1000),
        }
        document = docutils.core.publish_doctree(
            '.. include:: inc.rst\n', source_path=str(self.root / 'main.rst'),
            settings_overrides=settings)
        self.assertIn('no deps object passed', document.astext())
        # The internal default DependencyList receives the round paths.
        self.assertEqual(document.settings.record_dependencies.list,
                         ['inc.rst'])


class RoundIsolationTests(VerifiedInputsTestCase):

    def test_verified_bytes_are_not_carried_between_rounds(self) -> None:
        live = self.write_file('live.rst', b'version one\n')
        hashes = {'live.rst': sha256_hex(live.read_bytes())}
        main = '.. include:: live.rst\n'

        document, _deps = self.publish(main, hashes)
        self.assertIn('version one', document.astext())

        # Change the file after the round finished; the next round must
        # re-read and re-verify against the fixed manifest.
        live.write_bytes(b'version two\n')
        self.expect_value_error(main, hashes)

        hashes = {'live.rst': sha256_hex(live.read_bytes())}
        document, _deps = self.publish(main, hashes)
        self.assertIn('version two', document.astext())
        self.assertNotIn('version one', document.astext())

    def test_reuse_of_verified_bytes_within_one_round(self) -> None:
        live = self.write_file('live.rst', b'first version\n')
        guard = verified_inputs.VerifiedInputGuard(
            (str(self.root),
             {'live.rst': sha256_hex(b'first version\n')}, 1000))
        containing = str(self.root / 'main.rst')
        key1, raw1 = guard.load(containing, 'live.rst')
        self.assertEqual(key1, 'live.rst')
        self.assertEqual(raw1, b'first version\n')

        # The file changes between two uses in the same round; the guard
        # may keep using the bytes already verified this round.
        live.write_bytes(b'second version\n')
        key2, raw2 = guard.load(containing, 'live.rst')
        self.assertEqual(key2, 'live.rst')
        self.assertEqual(raw2, b'first version\n')
        self.assertEqual(guard.used_paths, ('live.rst',))


class LegacyAndSettingsTests(VerifiedInputsTestCase):

    def test_legacy_mode_without_verified_inputs_works_as_before(self) -> None:
        deps = docutils.utils.DependencyList()
        document = docutils.core.publish_doctree(
            CSV_MAIN_FIXTURE.read_text(encoding='utf-8'),
            source_path=str(CSV_MAIN_FIXTURE),
            settings_overrides={
                '_disable_config': True,
                'record_dependencies': deps,
            })
        self.assertIn('foo', document.astext())
        self.assertIn('bar', document.astext())
        self.assertEqual(len(deps.list), 1)
        self.assertEqual(Path(deps.list[0]).name, 'csv_data.txt')

    def test_file_insertion_disabled_still_blocks_includes(self) -> None:
        self.write_file('inc.rst', b'SHOULD NOT APPEAR')
        hashes = self.manifest('inc.rst')
        document, deps = self.publish(
            '.. include:: inc.rst\n', hashes,
            file_insertion_enabled=False, warning_stream='')
        self.assertNotIn('SHOULD NOT APPEAR', document.astext())
        messages = list(document.traverse(docutils.nodes.system_message))
        self.assertTrue(
            any(message['level'] == 2
                and 'directive disabled' in message.astext()
                for message in messages),
            msg=document.pformat())
        # The disabled directive never reached the guard.
        self.assertEqual(deps.list, [])

    def test_file_insertion_disabled_still_blocks_csv_file(self) -> None:
        self.write_file('data.csv', b'a,b\n1,2\n')
        hashes = self.manifest('data.csv')
        document, _deps = self.publish(
            '.. csv-table::\n   :file: data.csv\n', hashes,
            file_insertion_enabled=False, warning_stream='')
        # The directive is deactivated before any CSV parsing, so no
        # table node and none of the CSV cell content reaches the tree.
        self.assertEqual(list(document.traverse(docutils.nodes.table)), [])
        self.assertNotIn('a,b', document.astext())
        messages = list(document.traverse(docutils.nodes.system_message))
        self.assertTrue(
            any('deactivated' in message.astext()
                or 'directive disabled' in message.astext()
                for message in messages),
            msg=document.pformat())

    def test_works_with_repository_config_file_present(self) -> None:
        # The documented call does not pass _disable_config; make sure
        # the normal configuration-file processing does not interfere.
        self.copy_fixture(INCLUDE_FIXTURE)
        hashes = self.manifest('include.rst')
        deps = docutils.utils.DependencyList()
        document = docutils.core.publish_doctree(
            '.. include:: include.rst\n',
            source_path=str(self.root / 'main.rst'),
            settings_overrides={
                'verified_inputs': (str(self.root), hashes, 1_000_000),
                'record_dependencies': deps,
            })
        self.assertIn('Some include text.', document.astext())
        self.assertEqual(deps.list, ['include.rst'])


if __name__ == '__main__':
    unittest.main()
