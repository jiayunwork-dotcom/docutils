.. include:: ../header.rst

=====================================================
 Publishing a Public Version with Internal Content
=====================================================

:Author: Docutils developers
:Contact: docutils-develop@lists.sourceforge.net
:Date: $Date$
:Revision: $Revision$
:Copyright: This document has been placed in the public domain.

.. contents::

Overview
========

A common release workflow keeps one reStructuredText source that contains
both public content and internal-only material (draft notes, internal
substitution definitions, review comments).  The internal material is
marked with a class and removed with the ``strip_elements_with_classes``
setting::

    public_opts = {"strip_elements_with_classes": ["internal"]}

With the default substitution handling, however, substitution references
in the retained title and body are resolved *before* the class-marked
elements are stripped (the ``Substitutions`` transform runs at priority 220,
the ``StripClassesAndElements`` transform at priority 420).  As a result:

* a public ``|name|`` reference can be expanded from an
  ``.. |name| replace:: ...`` definition hidden inside the internal
  subtree;
* duplicate substitution definitions (one public, one internal) produce a
  "Duplicate substitution definition name" error while the source is still
  parsed -- before stripping -- and that message is written immediately
  to the caller-supplied ``warning_stream`` and later rendered into the
  HTML.

The ``public_substitutions`` switch (default ``False``) adds an explicit
public release path for this workflow.  It strips class-marked subtrees
first and resolves substitution references in the retained title and body
from the retained definitions only, with strict, deterministic name
selection.  The legacy behavior is unchanged when the switch is off.

The Call
========

Use `publish_doctree() <../api/publisher.html#publish-doctree>`__ to
obtain the public document tree and `publish_parts()
<../api/publisher.html#publish-parts>`__ with the HTML5 writer to obtain
the HTML parts, passing the same options to both calls:

.. code:: python

    import io
    from docutils.core import publish_doctree, publish_parts

    rst = """\
    Public Release Title |title|
    ============================

    Public body uses |pub| and the nested |chain| reference.

    .. container:: internal

       Internal paragraph with |secret|.

       .. |pub| replace:: INTERNAL-PUB
       .. |secret| replace:: SECRET-VALUE
       .. |chain| replace:: |secret|

    .. class:: internal

       .. |pub| replace:: INTERNAL-PUB-AGAIN

    .. |title| replace:: TITLE-VALUE
    .. |pub| replace:: PUBLIC-PUB
    .. |chain| replace:: |middle|
    .. |middle| replace:: PUBLIC-MIDDLE
    """

    public_opts = {
        "strip_elements_with_classes": ["internal"],
        "public_substitutions": True,
    }

    # The public document tree (internal nodes already removed).
    doctree = publish_doctree(rst, settings_overrides=public_opts)
    assert doctree["title"] == "Public Release Title TITLE-VALUE"

    # The same release as HTML parts; parts["title"] and parts["body"]
    # contain the same substitution results as the doctree.
    parts = publish_parts(
        rst, settings_overrides=public_opts, writer="html5")
    assert parts["title"] == "Public Release Title TITLE-VALUE"
    assert "PUBLIC-PUB" in parts["body"]
    assert "PUBLIC-MIDDLE" in parts["body"]
    assert "INTERNAL-PUB" not in parts["whole"]
    assert "SECRET-VALUE" not in parts["whole"]

Pass ``warning_stream`` (for example an ``io.StringIO``) inside the
options when you want to inspect diagnostics:

.. code:: python

    warnings = io.StringIO()
    opts = dict(public_opts, warning_stream=warnings)
    publish_doctree(rst, settings_overrides=opts)
    publish_parts(rst, settings_overrides=opts, writer="html5")
    assert "Duplicate substitution definition" not in warnings.getvalue()

The switch must be an actual boolean: ``True`` or ``False``.  A string
such as ``"true"``, an integer such as ``1`` or any other value raises
``ValueError`` from both entry points before processing starts.  The
default is disabled, so omitting the key (or passing ``False``) keeps the
traditional pipeline and diagnostics.

Stripping Rules
===============

* Every element whose ``classes`` attribute contains one of the configured
  class names is removed together with all of its descendants.
* The class may be declared on the container itself, for example with
  ``.. container:: internal`` or a directive ``:class: internal`` option.
* It may also be attached with the ``class`` directive:

  * with content, the class is added to each top-level child of the
    directive content;
  * without content, a pending marker attaches the class to the next
    visible element (the standard ``ClassAttribute`` transform).

The stripping is performed inside the public transform (priority 215,
after the pending ``ClassAttribute`` transform at 210 and before the
legacy ``Substitutions`` transform at 220, which is skipped in this mode).
A second stripping pass runs after substitution expansion, because
replacement content copied from a retained definition may itself carry a
stripped class.  This makes the ``publish_doctree`` result (the null
writer does not schedule the writer's strip transform) and the
``publish_parts(..., writer="html5")`` result consistent.

Substitution Selection Rules
============================

After stripping, the resolver builds its registry from the
``substitution_definition`` nodes still present in the tree.  For every
substitution reference occurring in retained title or body content:

1. The reference name and each declared definition name are normalized:
   leading and trailing whitespace is removed and every run of internal
   whitespace (spaces, tabs, newlines) is collapsed to one space.
2. An exact, case-sensitive match against normalized names is selected
   first.  If the exact group is non-empty, it is the selected group.
3. Only when there is no exact match is case-insensitive matching
   attempted (compare the lower-cased normalized names).
4. The selected group must contain **exactly one** definition.  Zero
   matches raise "Undefined substitution referenced"; two or more raise
   an ambiguity error.
5. Nested substitution references inside the selected definition are
   expanded with the same rules.  A chain that reaches a definition
   already on the current chain (a loop back to the same definition)
   raises a circular-reference error.

All of these failure conditions raise ``ValueError`` from **both**
``publish_doctree`` and ``publish_parts``.  References that are not
reachable directly or indirectly from a retained title or body are not
inspected: an unused definition with a missing or circular nested
reference does not affect the release.

Definitions are found from the tree regardless of their source position,
so a definition placed after the paragraph that references it works.
There is no cached or global state: moving definitions or alternating
between different strip lists across calls makes each publish judge
selection and stripping from that call's own input.

Diagnostics and the Warning Stream
==================================

In public mode the parser's legacy duplicate-substitution check is
bypassed for substitution definitions: no "Duplicate substitution
definition name" system message is generated while parsing, no message is
written to the caller's ``warning_stream`` at that early stage, and no
duplicate-name ``system_message`` node is attached to the tree.  The
strict multiplicity and chain checks above instead raise ``ValueError``
at the resolution stage.  Consequently, even when a publish ultimately
fails because of an unresolvable public chain, the duplicate-name notices
caused by internal same-name definitions never reach the caller's
warning stream, and neither internal content nor duplicate diagnostics
remain in a returned public tree or HTML part.

Other, unrelated diagnostics (for example a too-short title underline)
are still reported through the normal reporter and ``warning_stream``
mechanism.

Testing
=======

The regression tests live in
``test/test_transforms/test_public_substitutions.py``.  They reuse the
class-stripping fixtures of
``test/test_transforms/test_strip_elements_with_class.py`` (container
classes, ``.. class::`` with content and the pending next-element form)
and the nested/indirect substitution fixtures of
``test/test_transforms/test_substitutions.py`` (indirect chains, case
differences, whitespace and circular definitions).  Run them with::

    python3 -m unittest test.test_transforms.test_public_substitutions

See also the ``public_substitutions`` setting in
`Configuration Options <../user/config.html#public-substitutions>`_.

Command Line and Configuration
==============================

The switch is also available as the ``--public-substitutions`` /
``--no-public-substitutions`` command-line options and as the
``public_substitutions`` key in configuration files.  The programmatic
``settings_overrides`` contract described above additionally enforces the
strict boolean type; configuration and command-line boolean processing
accept the usual boolean spellings.
