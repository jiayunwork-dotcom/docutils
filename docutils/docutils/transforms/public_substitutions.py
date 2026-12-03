# $Id$
# Authors: Docutils developers
# Copyright: This module has been placed in the public domain.

"""
Strict substitution resolution for the public release path.

When the ``public_substitutions`` runtime setting is enabled, the
`PublicSubstitutions` transform implements the release workflow used by
``docutils.core.publish_doctree`` and ``docutils.core.publish_parts``
with ``settings_overrides={'public_substitutions': True,
'strip_elements_with_classes': [...]}``:

1. Elements carrying a class listed in ``strip_elements_with_classes``
   are removed together with their descendants (reusing the
   `~docutils.transforms.universal.StripClassesAndElements` logic).
2. Substitution references in the retained title and body content are
   resolved using *only* the substitution definitions that remain in
   the document tree.  Definitions written after the referencing
   paragraph are found as well.
3. Names are trimmed and internal runs of whitespace are collapsed to
   one space.  An exact (case-sensitive) match is preferred; only when
   there is no exact match is case-insensitive matching tried.  The
   group selected by either step must contain exactly one definition.
4. Nested substitution references follow the same rules.  A missing
   definition, an ambiguous match, or a reference chain that loops back
   to a definition already on the chain raises `ValueError`.
5. References that are not reachable (directly or indirectly) from
   retained title or body content are not inspected, so an unused
   broken or circular definition does not fail the release.

The legacy `~docutils.transforms.references.Substitutions` transform
keeps its original behaviour when the setting is off (the default).
"""

from __future__ import annotations

__docformat__ = 'reStructuredText'

import re

from docutils import nodes
from docutils.transforms import Transform
from docutils.transforms.universal import StripClassesAndElements

_WHITESPACE_RE = re.compile(r'\s+')


def normalize_substitution_name(name: str) -> str:
    """Return `name` with leading/trailing whitespace removed and every
    run of internal whitespace collapsed to a single space."""
    return _WHITESPACE_RE.sub(' ', name.strip())


def public_substitutions_enabled(settings) -> bool:
    """Return whether the public substitution path is enabled.

    The setting must be an actual `bool`; programmatic callers passing
    strings or integers get a `ValueError` (the same validation is done
    when processing ``settings_overrides`` in `docutils.core`).
    """
    value = getattr(settings, 'public_substitutions', False)
    if not isinstance(value, bool):
        raise ValueError(
            'The "public_substitutions" setting must be a boolean '
            f'(True or False); got {type(value).__name__}: {value!r}.')
    return value


class PublicSubstitutionResolver:
    """Resolve substitution references against retained definitions."""

    def __init__(self, document: nodes.document) -> None:
        self.document = document
        #: normalized exact name -> definition nodes declaring it
        self.exact_names: dict[str, list[nodes.substitution_definition]] = {}
        #: lower-cased normalized name -> definition nodes declaring it
        self.case_insensitive_names: dict[
            str, list[nodes.substitution_definition]] = {}
        #: definition nodes selected while resolving usage chains
        self.reachable_definitions: set[nodes.substitution_definition] = set()
        self._register_definitions()

    def _register_definitions(self) -> None:
        # Build the registry from the *current* tree, i.e. after class
        # stripping.  Definitions inside removed subtrees are gone and
        # therefore cannot influence public selection, wherever they
        # were placed in the source.
        for subdef in self.document.findall(nodes.substitution_definition):
            for raw_name in subdef.get('names', []):
                name = normalize_substitution_name(raw_name)
                self.exact_names.setdefault(name, []).append(subdef)
                self.case_insensitive_names.setdefault(
                    name.lower(), []).append(subdef)

    def select_definition(self, refname: str) -> nodes.substitution_definition:
        """Select the unique definition for `refname` using the
        exact-first, case-insensitive-fallback rule.

        Raise `ValueError` if no definition matches or the selected
        group contains more than one definition.
        """
        name = normalize_substitution_name(refname)
        exact_group = self.exact_names.get(name)
        if exact_group:
            if len(exact_group) != 1:
                raise ValueError(
                    'Ambiguous substitution reference "%s": %d retained '
                    'definitions match the exact name.  The public '
                    'release requires exactly one.'
                    % (name, len(exact_group)))
            return exact_group[0]
        case_group = self.case_insensitive_names.get(name.lower())
        if not case_group:
            raise ValueError(
                'Undefined substitution referenced: "%s".' % name)
        if len(case_group) != 1:
            raise ValueError(
                'Ambiguous substitution reference "%s": %d retained '
                'definitions match ignoring case.  The public release '
                'requires exactly one (add an exact-name definition or '
                'remove the duplicates).' % (name, len(case_group)))
        return case_group[0]

    def resolve_usage_references(self) -> None:
        """Resolve every substitution reference outside a definition.

        These are the references occurring in retained titles,
        paragraphs and other body content.  Nested references inside
        selected definitions are expanded recursively; references in
        definitions that no usage reaches are left untouched.
        """
        usage_refs = [
            ref for ref in self.document.findall(nodes.substitution_reference)
            if not self._inside_substitution_definition(ref)]
        for ref in usage_refs:
            inserted = self.expand_reference(ref, [])
            self._note_referenced_nodes(inserted)
        # Materialize the expansion of nested references inside the
        # original reachable definitions as well, so the returned
        # document tree is fully resolved.  Unreachable definitions
        # are deliberately not inspected.
        for subdef in tuple(self.reachable_definitions):
            for nested_ref in tuple(
                    subdef.findall(nodes.substitution_reference)):
                inserted = self.expand_reference(nested_ref, [subdef])
                self._note_referenced_nodes(inserted)

    @staticmethod
    def _inside_substitution_definition(node: nodes.Node) -> bool:
        parent = node.parent
        while parent is not None:
            if isinstance(parent, nodes.substitution_definition):
                return True
            parent = parent.parent
        return False

    def expand_reference(self,
                          ref: nodes.substitution_reference,
                          chain: list[nodes.substitution_definition],
                          ) -> list[nodes.Node]:
        """Replace `ref` with the fully expanded contents of the unique
        definition selected for its name, recursively resolving nested
        references with the same rules.

        Return the inserted top-level nodes (the expanded definition
        children) for reference-name registration by the caller.
        """
        refname = ref.get('refname', '')
        subdef = self.select_definition(refname)
        if any(subdef is ancestor for ancestor in chain):
            raise ValueError(
                'Circular substitution definition chain detected at '
                'reference "%s": the chain loops back to the same '
                'definition.' % normalize_substitution_name(refname))
        self.reachable_definitions.add(subdef)
        self._apply_trim_options(ref, subdef)
        replacement = subdef.deepcopy()
        for nested_ref in tuple(
                replacement.findall(nodes.substitution_reference)):
            self.expand_reference(nested_ref, chain + [subdef])
        inserted = list(replacement.children)
        ref.replace_self(inserted)
        return inserted

    @staticmethod
    def _apply_trim_options(ref: nodes.substitution_reference,
                            subdef: nodes.substitution_definition) -> None:
        """Honour the ``:ltrim:``/``:rtrim:``/``:trim:`` options of the
        selected definition, mirroring `Substitutions`."""
        parent = ref.parent
        if parent is None:
            return
        index = parent.index(ref)
        if 'ltrim' in subdef.attributes or 'trim' in subdef.attributes:
            if index > 0 and isinstance(parent[index - 1], nodes.Text):
                parent[index - 1] = parent[index - 1].rstrip()
        if 'rtrim' in subdef.attributes or 'trim' in subdef.attributes:
            if (len(parent) > index + 1
                    and isinstance(parent[index + 1], nodes.Text)):
                parent[index + 1] = parent[index + 1].lstrip()

    def _note_referenced_nodes(self, nodes_list) -> None:
        """Register copied hyperlink-like nodes with the document so
        the later reference-resolution transforms can link them."""
        for node in nodes_list:
            for referential in node.findall(nodes.Referential,
                                            include_self=True):
                if 'refname' in referential:
                    self.document.note_refname(referential)


class PublicSubstitutions(Transform):
    """
    Public release transform: strip class-marked elements and resolve
    substitution references with the strict public-name rules.

    Priority 215 runs after `~docutils.transforms.misc.ClassAttribute`
    (210, attaching ``.. class::`` to the next element) and before the
    legacy `~docutils.transforms.references.Substitutions` (220), which
    is skipped when this setting is enabled.
    """

    default_priority = 215

    def apply(self) -> None:
        if not public_substitutions_enabled(self.document.settings):
            return
        # Strip before collecting definitions so that declarations inside
        # class-marked subtrees are invisible to the resolver.  Run the
        # same strip pass again after expansion because replacement
        # content copied from a definition may itself carry a stripped
        # class; this also makes `publish_doctree` (null writer, which
        # does not schedule the writer's StripClassesAndElements) and
        # `publish_parts(writer="html5")` produce the same tree.
        StripClassesAndElements(self.document).apply()
        resolver = PublicSubstitutionResolver(self.document)
        resolver.resolve_usage_references()
        StripClassesAndElements(self.document).apply()


def apply_public_substitutions(document: nodes.document) -> None:
    """Convenience entry point: run the `PublicSubstitutions` logic on
    `document` (used by tests and alternative publish paths)."""
    PublicSubstitutions(document).apply()
