#! /usr/bin/env python3

# $Id$
# Author: Docutils developers
# Copyright: This module has been placed in the public domain.

"""
Tests for the public release substitution path.

The release path is the one described in the task:

* ``docutils.core.publish_doctree(rst, settings_overrides=public_opts)``
  builds the public document tree, and
* ``docutils.core.publish_parts(rst, settings_overrides=public_opts,
  writer="html5")`` builds the public HTML parts,

with ``public_opts = {"strip_elements_with_classes": ["internal"],
"public_substitutions": True}``.

The RST fixtures reuse the patterns from
``test_transforms/test_strip_elements_with_class.py`` (classes declared
on a container, attached with ``.. class::`` both with content and as
a pending marker for the next element) and from
``test_transforms/test_substitutions.py`` (indirect/nested chains,
case differences, whitespace in names and circular definitions).
"""

from __future__ import annotations

import html
import io
import re
import sys
import unittest
from pathlib import Path

if __name__ == '__main__':
    # prepend the "docutils root" to the Python library path
    # so we import the local `docutils` package.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from docutils import nodes
from docutils.core import publish_doctree, publish_parts
from docutils.frontend import get_default_settings
from docutils.parsers.rst import Parser
from docutils.transforms.public_substitutions import (
    normalize_substitution_name,
    PublicSubstitutionResolver,
)

#: The option dictionary from the release-path specification.
PUBLIC_OPTS = {
    'strip_elements_with_classes': ['internal'],
    'public_substitutions': True,
}

#: Main fixture: a title and body references, several internal same-name
#: definitions hidden in class-marked subtrees (container class,
#: ``.. class::`` with content and the pending next-element form),
#: definitions placed after their references, and a nested chain.
MAIN_RST = """\
Public Release Title |title-ref|
=======================================

This is the public body with |pub| and the nested |chain| reference.

A definition after its reference works too: |late|.

.. container:: internal

   Internal paragraph with |secret| and |pub|.

   .. |pub| replace:: INTERNAL-PUB
   .. |secret| replace:: SECRET-VALUE
   .. |chain| replace:: |secret|
   .. |dup| replace:: INTERNAL-DUP-1

.. class:: internal

   .. |dup| replace:: INTERNAL-DUP-2

.. class:: internal

   This paragraph is tagged by the class directive content and uses |pub|.

.. class:: internal

This pending-class paragraph must be stripped and uses |pub|.

.. |title-ref| replace:: TITLE-VALUE
.. |pub| replace:: PUBLIC-PUB
.. |chain| replace:: |middle|
.. |middle| replace:: PUBLIC-MIDDLE
.. |late| replace:: LATE-DEF
"""

#: Internal duplicate names plus a public chain that cannot be resolved.
FAIL_RST = """\
Broken Public Title |bad|
=========================

Body uses |bad| and the surviving |ok|.

.. container:: internal

   .. |ok| replace:: INTERNAL-OK
   .. |dup| replace:: INTERNAL-DUP-1
   .. |dup| replace:: INTERNAL-DUP-2

.. class:: internal

   .. |dup| replace:: INTERNAL-DUP-3

.. |ok| replace:: PUBLIC-OK
.. |bad| replace:: |does-not-exist|
"""


def html_to_text(fragment: str) -> str:
    """Return the visible text of an HTML fragment as one normalized line."""
    fragment = re.sub(r'<(script|style)[^>]*>.*?</\1>', '', fragment,
                      flags=re.DOTALL | re.IGNORECASE)
    fragment = re.sub(r'<[^>]+>', '', fragment)
    return ' '.join(html.unescape(fragment).split())


def publish_both(rst, overrides=None, writer='html5'):
    """Run both release entry points with fresh warning streams.

    Return ``(doctree, doctree_warning_text, parts, parts_warning_text)``.
    """
    opts = {'_disable_config': True}
    if overrides:
        opts.update(overrides)

    tree_stream = io.StringIO()
    tree_opts = dict(opts)
    tree_opts['warning_stream'] = tree_stream
    doctree = publish_doctree(rst, settings_overrides=tree_opts)

    parts_stream = io.StringIO()
    parts_opts = dict(opts)
    parts_opts['warning_stream'] = parts_stream
    parts = publish_parts(rst, settings_overrides=parts_opts, writer=writer)

    return (doctree, tree_stream.getvalue(),
            parts, parts_stream.getvalue())


class SettingTestCase(unittest.TestCase):
    """The ``public_substitutions`` switch is a strict boolean."""

    def test_default_is_false_and_legacy_behavior_unchanged(self):
        settings = get_default_settings(Parser)
        self.assertIs(settings.public_substitutions, False)

        # Without the switch, the original pipeline runs: the duplicate
        # substitution error is emitted during parsing and written to
        # the caller's warning stream (and rendered into the HTML).
        rst = """\
Legacy body |pub|.

.. class:: internal

   .. |pub| replace:: INTERNAL-PUB

.. |pub| replace:: PUBLIC-PUB
"""
        stream = io.StringIO()
        parts = publish_parts(
            rst, writer='html5',
            settings_overrides={
                '_disable_config': True,
                'strip_elements_with_classes': ['internal'],
                'warning_stream': stream})
        self.assertIn('Legacy body PUBLIC-PUB.', html_to_text(parts['body']))
        self.assertIn('Duplicate substitution definition name: "pub".',
                      stream.getvalue())
        self.assertIn('Duplicate substitution definition name',
                      parts['body'])

    def test_explicit_false_uses_legacy_path(self):
        doctree, tree_ws, parts, parts_ws = publish_both(
            MAIN_RST, {'public_substitutions': False})
        # Legacy resolution uses the last registered definition globally;
        # the internal duplicate diagnostics reach the streams/tree.
        self.assertIn('Duplicate substitution definition name', tree_ws)
        self.assertIn('Duplicate substitution definition name', parts_ws)
        self.assertIn('Duplicate substitution definition name',
                      parts['body'])
        self.assertIn('INTERNAL-DUP', doctree.pformat())

    def test_non_boolean_raises_value_error_on_both_entry_points(self):
        for bad_value in ('true', 'yes', '1', 1, 0, None, 2.0, ['True']):
            with self.subTest(bad_value=bad_value):
                with self.assertRaises(ValueError):
                    publish_doctree(
                        'Plain document.',
                        settings_overrides={
                            '_disable_config': True,
                            'public_substitutions': bad_value})
                with self.assertRaises(ValueError):
                    publish_parts(
                        'Plain document.', writer='html5',
                        settings_overrides={
                            '_disable_config': True,
                            'public_substitutions': bad_value})

    def test_boolean_values_are_accepted(self):
        for value in (True, False):
            doctree = publish_doctree(
                'Plain document.',
                settings_overrides={'_disable_config': True,
                                    'public_substitutions': value})
            self.assertIsInstance(doctree, nodes.document)
            parts = publish_parts(
                'Plain document.', writer='html5',
                settings_overrides={'_disable_config': True,
                                    'public_substitutions': value})
            self.assertIn('Plain document.', html_to_text(parts['body']))


class NameNormalizationTestCase(unittest.TestCase):
    def test_normalize_substitution_name(self):
        self.assertEqual('foo bar', normalize_substitution_name('  foo bar  '))
        self.assertEqual('foo bar baz',
                         normalize_substitution_name('foo   bar\t\n baz'))
        self.assertEqual('Foo Bar', normalize_substitution_name('Foo Bar'))
        self.assertEqual('', normalize_substitution_name(' \t\n '))

    def test_internal_whitespace_collapses_across_ref_and_def(self):
        rst = """\
Use |Foo   Bar| with extra spaces.

.. |Foo Bar| replace:: WHITESPACE-OK
"""
        doctree, tree_ws, parts, parts_ws = publish_both(rst, PUBLIC_OPTS)
        self.assertEqual('', tree_ws)
        self.assertEqual('', parts_ws)
        self.assertIn('Use WHITESPACE-OK with extra spaces.',
                      html_to_text(parts['body']))
        self.assertIn('WHITESPACE-OK', doctree.astext())

    def test_exact_name_preferred_over_case_insensitive_group(self):
        rst = """\
Exact reference |Foo Bar|.

.. |Foo Bar| replace:: EXACT-MATCH
.. |FOO BAR| replace:: CASE-INSENSITIVE-ALTERNATIVE
"""
        doctree, tree_ws, parts, parts_ws = publish_both(rst, PUBLIC_OPTS)
        self.assertEqual('', tree_ws)
        self.assertEqual('', parts_ws)
        body_text = html_to_text(parts['body'])
        self.assertIn('Exact reference EXACT-MATCH.', body_text)
        self.assertNotIn('CASE-INSENSITIVE-ALTERNATIVE', body_text)
        # The exact group is unique even though a CI alternative exists.
        resolver = PublicSubstitutionResolver(doctree)
        self.assertIsNotNone(resolver.select_definition('Foo Bar'))

    def test_unique_case_insensitive_fallback(self):
        rst = """\
Case differs |FOO|.

.. |foo| replace:: CASE-ONLY
"""
        _doctree, _tree_ws, parts, _parts_ws = publish_both(rst, PUBLIC_OPTS)
        self.assertIn('Case differs CASE-ONLY.', html_to_text(parts['body']))


class PublicReleaseFixtureTestCase(unittest.TestCase):
    """The main class-stripping + nested-substitution fixture."""

    @classmethod
    def setUpClass(cls):
        cls.doctree, cls.tree_ws, cls.parts, cls.parts_ws = publish_both(
            MAIN_RST, PUBLIC_OPTS)

    def test_no_duplicate_diagnostics_in_streams(self):
        self.assertEqual('', self.tree_ws)
        self.assertEqual('', self.parts_ws)

    def test_class_matched_nodes_and_descendants_are_removed(self):
        classed = [n for n in self.doctree.findall(nodes.Element)
                   if 'internal' in n.get('classes', [])]
        self.assertEqual([], classed)
        # No system messages (in particular no duplicate-name errors)
        # remain in the public tree.
        self.assertEqual([], list(self.doctree.findall(nodes.system_message)))
        # All internal marker content is gone from tree and HTML.
        for marker in ('INTERNAL-PUB', 'SECRET-VALUE', 'INTERNAL-DUP-1',
                        'INTERNAL-DUP-2', 'Internal paragraph',
                        'tagged by the class directive',
                        'pending-class paragraph'):
            self.assertNotIn(marker, self.doctree.pformat())
            self.assertNotIn(marker, self.parts['whole'])

    def test_only_retained_definitions_remain(self):
        names = set()
        for subdef in self.doctree.findall(nodes.substitution_definition):
            names.update(subdef['names'])
        self.assertEqual(
            {'title-ref', 'pub', 'chain', 'middle', 'late'}, names)

    def test_title_uses_retained_definition(self):
        title_nodes = list(self.doctree.findall(nodes.title))
        self.assertEqual(1, len(title_nodes))
        self.assertEqual('Public Release Title TITLE-VALUE',
                         title_nodes[0].astext())
        # DocTitle metadata captured after the early resolution transform.
        self.assertEqual('Public Release Title TITLE-VALUE',
                         self.doctree['title'])
        self.assertEqual('Public Release Title TITLE-VALUE',
                         html_to_text(self.parts['title']))

    def test_body_uses_retained_nested_chain_and_late_definition(self):
        body_paragraphs = [p.astext()
                           for p in self.doctree.findall(nodes.paragraph)]
        self.assertIn(
            'This is the public body with PUBLIC-PUB and the nested '
            'PUBLIC-MIDDLE reference.', body_paragraphs)
        self.assertIn(
            'A definition after its reference works too: LATE-DEF.',
            body_paragraphs)
        body_text = html_to_text(self.parts['body'])
        self.assertIn(
            'This is the public body with PUBLIC-PUB and the nested '
            'PUBLIC-MIDDLE reference.', body_text)
        self.assertIn(
            'A definition after its reference works too: LATE-DEF.', body_text)

    def test_doctree_and_html_parts_share_same_replacement_result(self):
        tree_body = ' '.join(
            p.astext() for p in self.doctree.findall(nodes.paragraph))
        self.assertEqual(' '.join(tree_body.split()),
                         html_to_text(self.parts['body']))
        self.assertEqual(
            ' '.join(list(self.doctree.findall(nodes.title))[0].astext().split()),
            html_to_text(self.parts['title']))

    def test_no_unresolved_usage_references_remain(self):
        leftover = [
            ref for ref in self.doctree.findall(nodes.substitution_reference)
            if not PublicSubstitutionResolver._inside_substitution_definition(
                ref)]
        self.assertEqual([], leftover)

    def test_html_contains_no_system_messages(self):
        self.assertNotIn('system-message', self.parts['body'])
        self.assertNotIn('Duplicate substitution definition name',
                         self.parts['body'])


class ReleaseErrorsTestCase(unittest.TestCase):
    """Missing, ambiguous and circular chains raise ValueError in both
    entry points; internal duplicate diagnostics never leak."""

    def assertBothRaise(self, rst, expected_message, **overrides):
        opts = dict(PUBLIC_OPTS)
        opts.update(overrides)
        opts['_disable_config'] = True

        tree_stream = io.StringIO()
        tree_opts = dict(opts)
        tree_opts['warning_stream'] = tree_stream
        with self.assertRaises(ValueError) as tree_cm:
            publish_doctree(rst, settings_overrides=tree_opts)
        self.assertIn(expected_message, str(tree_cm.exception))

        parts_stream = io.StringIO()
        parts_opts = dict(opts)
        parts_opts['warning_stream'] = parts_stream
        with self.assertRaises(ValueError) as parts_cm:
            publish_parts(rst, settings_overrides=parts_opts, writer='html5')
        self.assertIn(expected_message, str(parts_cm.exception))

        # The duplicate-name notices caused by internal same-name
        # definitions must not reach the caller's warning streams,
        # even though publishing failed.
        self.assertNotIn('Duplicate substitution definition',
                         tree_stream.getvalue())
        self.assertNotIn('Duplicate substitution definition',
                         parts_stream.getvalue())
        return tree_cm.exception

    def test_undefined_reference_raises(self):
        self.assertBothRaise('Body uses |missing-name|.\n',
                             'Undefined substitution referenced: '
                             '"missing-name"')

    def test_duplicate_exact_retained_definitions_raise(self):
        rst = """\
Use |foo| now.

.. |foo| replace:: first
.. |foo| replace:: second
"""
        self.assertBothRaise(rst, 'Ambiguous substitution reference "foo"')
        self.assertBothRaise(rst, 'exact name')

    def test_duplicate_case_insensitive_group_raises(self):
        rst = """\
Use |Foo| now.

.. |foo| replace:: lower
.. |FOO| replace:: upper
"""
        self.assertBothRaise(rst, 'Ambiguous substitution reference "Foo"')
        self.assertBothRaise(rst, 'ignoring case')

    def test_self_cycle_raises(self):
        rst = """\
Use |sub| now.

.. |sub| replace:: |sub|
"""
        self.assertBothRaise(rst, 'Circular substitution definition chain')

    def test_mutual_cycle_raises(self):
        rst = """\
Use |a| now.

.. |a| replace:: |b|
.. |b| replace:: |a|
"""
        self.assertBothRaise(rst, 'Circular substitution definition chain')

    def test_internal_duplicates_do_not_leak_when_public_chain_fails(self):
        self.assertBothRaise(
            FAIL_RST, 'Undefined substitution referenced: "does-not-exist"')
        # The helper verifies that neither warning stream contains the
        # legacy duplicate-name diagnostic for the three internal defs.

    def test_internal_duplicates_with_ambiguous_public_choice(self):
        rst = """\
Use |foo|.

.. container:: internal

   .. |foo| replace:: INTERNAL-ONE
   .. |foo| replace:: INTERNAL-TWO

.. |foo| replace:: PUBLIC-ONE
.. |foo| replace:: PUBLIC-TWO
"""
        self.assertBothRaise(rst, 'Ambiguous substitution reference "foo"')


class UnusedReferencesTestCase(unittest.TestCase):
    """References not reachable from retained title/body are not checked."""

    def test_unused_broken_and_circular_definitions_are_ignored(self):
        rst = """\
Only the good reference |good| matters.

.. |good| replace:: GOOD-RESULT
.. |unused-missing| replace:: |never-defined|
.. |unused-cycle| replace:: |unused-cycle|
"""
        doctree, tree_ws, parts, parts_ws = publish_both(rst, PUBLIC_OPTS)
        self.assertEqual('', tree_ws)
        self.assertEqual('', parts_ws)
        self.assertIn('Only the good reference GOOD-RESULT matters.',
                      html_to_text(parts['body']))
        self.assertNotIn('never-defined', parts['body'])
        self.assertNotIn('unused-cycle', parts['body'])
        # The unused declarations are still present in the tree but
        # their references were never traversed.
        self.assertTrue(
            list(doctree.findall(nodes.substitution_definition)))


class PerCallInputTestCase(unittest.TestCase):
    """Each publish call judges selection and stripping from its own
    input; moving definitions or interleaving different strip lists
    must not leak state between calls."""

    SCENARIO_X = """\
X Title |n|
===========

X body |n|.

.. container:: internal

   .. |n| replace:: INTERNAL-X

.. |n| replace:: PUBLIC-X
"""

    SCENARIO_Y = """\
Y Title |n|
===========

.. |n| replace:: PUBLIC-Y-FIRST

Y body |n|.

.. class:: secret

   .. |n| replace:: SECRET-Y

.. container:: other

   kept other container
"""

    def test_interleaved_different_strip_lists(self):
        for round_number in range(3):
            with self.subTest(round=round_number):
                dx, _wx, px, _wpx = publish_both(
                    self.SCENARIO_X,
                    {**PUBLIC_OPTS,
                     'strip_elements_with_classes': ['internal']})
                dy, _wy, py, _wpy = publish_both(
                    self.SCENARIO_Y,
                    {**PUBLIC_OPTS,
                     'strip_elements_with_classes': ['secret']})

                self.assertEqual('X Title PUBLIC-X',
                                 html_to_text(px['title']))
                self.assertIn('X body PUBLIC-X.', html_to_text(px['body']))
                self.assertNotIn('INTERNAL-X', px['whole'])
                self.assertFalse(
                    [n for n in dx.findall(nodes.Element)
                     if 'internal' in n.get('classes', [])])

                self.assertEqual('Y Title PUBLIC-Y-FIRST',
                                 html_to_text(py['title']))
                self.assertIn('Y body PUBLIC-Y-FIRST.',
                              html_to_text(py['body']))
                self.assertIn('kept other container',
                              html_to_text(py['body']))
                self.assertNotIn('SECRET-Y', py['whole'])
                self.assertFalse(
                    [n for n in dy.findall(nodes.Element)
                     if 'secret' in n.get('classes', [])])


if __name__ == '__main__':
    unittest.main()
