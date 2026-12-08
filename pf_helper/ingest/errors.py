"""The error an index build stops with.

In a module of its own so that the content sources can raise it: `build` imports
the sources, so they cannot import it back.
"""

from __future__ import annotations


class IngestError(Exception):
    """The index could not be built.

    ``str()`` of the error is a complete message for the person running the
    program: what went wrong and what to do about it.
    """
