"""Starter canonical Huffman codec (incomplete)."""

from __future__ import annotations

from .errors import CompressionError

# Populate full RFC 7541 Appendix B Huffman code table (257 entries).
HUFFMAN_TABLE: tuple[tuple[int, int], ...] = ()


def huffman_encode(data: bytes) -> bytes:
    """Encode bytes using the RFC 7541 canonical Huffman code."""
    raise NotImplementedError("huffman_encode not implemented")


def huffman_decode(data: bytes) -> bytes:
    """Decode RFC 7541 canonical Huffman bytes with strict EOS/padding checks."""
    raise CompressionError("huffman_decode not implemented")
