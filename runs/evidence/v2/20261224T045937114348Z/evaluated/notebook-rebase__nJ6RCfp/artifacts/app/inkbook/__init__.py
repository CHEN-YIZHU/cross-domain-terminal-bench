"""Inkbook editor integration.

The package exposes a single entry point, :func:`inkbook.plugin.handle`, which
processes one editor batch (``start`` and an optional ``stale`` retry) and
returns the protocol reply.
"""

__all__ = ["plugin"]
