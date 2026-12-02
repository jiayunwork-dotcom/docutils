.. include:: ../header.rst

====================================
 Verified Inputs for Includes
====================================

:Author: Claude Code
:Contact: docutils-develop@lists.sourceforge.net
:Date: $Date$
:Revision: $Revision$
:Copyright: This document has been placed in the public domain.

.. contents::

Overview
========

When Docutils publishes reStructuredText, the "include" directive and
the "csv-table" directive's ``:file:`` option read files from the
file system relative to the document that contains the directive.
In a hosted or multi-tenant setup you may want to allow expansion
only of a fixed set of trusted, integrity-checked fragments and CSV
files.

The programmatic ``verified_inputs`` runtime setting switches
``docutils.core.publish_doctree()`` (and the other ``publish_*``
convenience functions) into a locked mode: every expanded file must
be inside a trusted root directory, be listed in a per-publish
SHA-256 manifest, be a regular non-symlink file and fit a byte
budget.  Every violation raises ``ValueError``.

The feature is opt-in and programmatic only.  Without the
``verified_inputs`` setting Docutils behaves exactly as before.

The Call
========

.. code:: python

    import hashlib
    from pathlib import Path

    import docutils.core
    import docutils.utils

    root = Path('/srv/rst-project')             # absolute trusted directory
    main = root / 'main.rst'                   # absolute path of the main draft
    source = main.read_text(encoding='utf-8')   # main content is supplied by you

    hashes = {
        'fragments/intro.rst': hashlib.sha256(
            (root / 'fragments/intro.rst').read_bytes()).hexdigest(),
        'data/table.csv': hashlib.sha256(
            (root / 'data/table.csv').read_bytes()).hexdigest(),
    }
    max_bytes = 1_000_000

    dependencies = docutils.utils.DependencyList()

    document = docutils.core.publish_doctree(
        source,
        source_path=str(main),
        settings_overrides={
            'verified_inputs': (str(root), hashes, max_bytes),
            'record_dependencies': dependencies,
        })

The returned value is the built ``docutils.nodes.document`` tree.

Parameters
----------

``root``
  Absolute path (``str`` or path-like) of the trusted directory.  It
  must be absolute, exist and be a directory.

``hashes``
  Mapping of normalized root-relative POSIX paths (``'/'``
  separators; no leading ``'/'``; no ``'.'`` or ``'..'`` path
  components) to lowercase 64-character SHA-256 hexadecimal digests
  of the **complete raw file bytes**.  The mapping is copied and
  validated when the publish starts, fixing the manifest for this
  round.

``max_bytes``
  Non-negative ``int`` total byte budget for the round.

``source`` and ``source_path=main``
  The main document text is passed by the caller (it is never read
  from disk by the guard).  ``source_path`` is the absolute path of
  the main draft inside ``root``; top-level directives resolve their
  relative paths from its directory.

Enforced Rules
==============

* Paths of ``include`` arguments -- normal inclusion, ``:literal:``
  and ``:code:`` -- and of ``csv-table`` ``:file:`` are resolved
  relative to the **file containing the directive**.  For directives
  in the main document this is ``main``; for directives inside an
  included fragment it is that fragment's root-relative path, so
  nested includes and ``..`` traversal keep working after
  normalization.
* After normalization the path must remain inside ``root`` and must
  be a key of the manifest.
* Absolute paths and arguments starting with ``'<'`` (the standard
  include form ``.. include:: <name>``) are rejected.
* Every component of the root-relative path is checked with
  ``lstat``: symlinks, including symlinked directories, are
  rejected.  The file is then opened with ``O_NOFOLLOW`` and
  ``fstat`` must identify a regular file.
* Decoding, line/text clipping (``start-line``, ``end-line``,
  ``start-after``, ``end-before``) and CSV parsing only ever see
  raw bytes whose SHA-256 digest matches the manifest.
* The ``include`` directive's ``:parser:`` option is rejected, since
  it would hand the verified text to another parser.
* The ``raw`` directive's ``:file:`` and ``:url:`` options and the
  ``csv-table`` ``:url:`` option are rejected.  Inline ``raw``
  content and inline CSV content in the document text remain
  allowed.
* The existing ``file_insertion_enabled`` setting still takes
  precedence: when it is false, file insertion by ``include`` and
  ``csv-table`` is disabled with the usual warning before the
  verified-input guard runs.  The ``raw_enabled`` setting is
  honored as usual.

Byte Budget
===========

Each canonical path is charged at most once, using the byte count of
its complete file, even when the same path is used by several
directives or in several directive forms.  The sum of charged sizes
must not exceed ``max_bytes``.

When a new path is read, the read is capped at
``remaining_bytes + 1``: if the complete file would exceed the
budget, at most one byte beyond the remaining quota is read before
the publish aborts.  An empty file is accepted with
``max_bytes=0`` when the digest of the empty bytes
(``e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855``)
is listed.

Within one publish, bytes already verified for a canonical path are
reused for later uses of that path; a file that changes between two
uses therefore does not invalidate the round.  Every new
``publish_doctree`` call creates a fresh guard, re-reads and
re-verifies all files, and never reuses bytes verified in an earlier
round.

Dependency Recording
====================

The ``record_dependencies`` override is normally an existing
``docutils.utils.DependencyList`` object (it may also be attached to
an output file with ``DependencyList('dependencies.txt')``).  In
verified-input mode the round records the canonical root-relative
paths actually used, in first-use order and deduplicated.  The
caller's list is updated only after the document tree has been built
successfully:

.. code:: python

    print(dependencies.list)
    # e.g. ['fragments/intro.rst', 'data/table.csv']

If parameter validation fails, a file cannot be read, a path leaves
the root or is missing from the manifest, a symlink or non-regular
file is encountered, a digest mismatches or the byte budget is
exceeded, ``publish_doctree`` raises ``ValueError``.  In that case
the caller's ``DependencyList`` -- its ``.list`` attribute and any
dependency output file -- is left exactly as it was before the call.

If no ``record_dependencies`` override is supplied, the used paths
are recorded on the internal default list, available as
``document.settings.record_dependencies.list`` after a successful
publish.

Testing
=======

The repository contains ``test/test_verified_inputs.py``.  It builds
trusted roots from the existing include and CSV fixtures --
``test/data/include.rst``, ``test/data/csv_data.txt`` and
``test/data/csv_dep.rst``, plus the recursive include chain under
``test/test_parsers/test_rst/test_directives/`` -- and covers the
successful paths, every rejection reason, quota boundary behavior,
dependency commit ordering and failure atomicity, and per-round
re-verification.

Run just the new tests with::

    python -m unittest test.test_verified_inputs

or the complete suite from the ``test`` directory with::

    python alltests.py

See also `Deploying Docutils Securely <security.html>`__ for the
general file-insertion and ``file_insertion_enabled`` settings.
