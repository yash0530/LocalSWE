# Task: HTTP/2 Binary Framing, HPACK Codec, and Stream/Flow-Control Multiplexer (`h2proto`)

Complete and harden the HTTP/2 protocol library in `h2proto/` to conform to
**RFC 7541** (HPACK header compression & canonical Huffman coding) and
**RFC 7540** (HTTP/2 binary frame parsing, `HEADERS`/`CONTINUATION` reassembly,
stream state machine, and connection/per-stream flow control).

Pure Python standard library only (Python >= 3.11).

## Module Layout

- `h2proto/__init__.py` — public exports
- `h2proto/errors.py` — `ErrorCode`, `H2Error`, `H2ConnectionError`, `H2StreamError`, `CompressionError`, `FrameError`, `IncompleteFrameError`
- `h2proto/huffman.py` — RFC 7541 Appendix B canonical Huffman table, `huffman_encode`, `huffman_decode`
- `h2proto/hpack.py` — `STATIC_TABLE`, `encode_int`, `decode_int`, `encode_string`, `decode_string`, `DynamicTable`, `Encoder`, `Decoder`
- `h2proto/frames.py` — `FrameType`, `SettingId`, flag constants, `Frame`, `parse_frame`, `serialize_frame`, typed frame payload helpers
- `h2proto/conn.py` — `StreamState`, `Stream`, event dataclasses, `H2Connection`

## Required Public API & Protocol Semantics

### 1. Errors (`h2proto/errors.py`)
- `ErrorCode(IntEnum)` matching RFC 7540 §7 (`NO_ERROR = 0x0` .. `HTTP_1_1_REQUIRED = 0xD`).
- `H2Error(Exception)` carrying `.code: ErrorCode` and `.stream_id: int | None`.
- `H2ConnectionError(H2Error)`, `H2StreamError(H2Error)`, `CompressionError(H2ConnectionError)`, `FrameError(H2ConnectionError)`, `IncompleteFrameError(ValueError)`.

### 2. Canonical Huffman (`h2proto/huffman.py`)
- `HUFFMAN_TABLE`: 257 `(code, bit_length)` entries from RFC 7541 Appendix B (symbols `0..255` + EOS `256`).
- `huffman_encode(data: bytes) -> bytes`: pads trailing bits with `1`s to the next octet boundary.
- `huffman_decode(data: bytes) -> bytes`:
  - Raises `CompressionError` if the EOS symbol (256) appears anywhere in the bitstream.
  - Raises `CompressionError` if trailing padding is longer than 7 bits or is not all `1` bits.

### 3. HPACK (`h2proto/hpack.py`)
- `STATIC_TABLE`: exact 61-entry RFC 7541 Appendix A tuple of `(name, value)` pairs.
- `encode_int(value: int, prefix_bits: int, prefix_mask: int = 0) -> bytes`
- `decode_int(data: bytes, offset: int, prefix_bits: int) -> tuple[int, int]`
  - Raises `CompressionError` on truncated input, invalid `prefix_bits`, or integer overflow / excessive continuation bytes.
- `encode_string(value: str | bytes, huffman: bool = False) -> bytes`
- `decode_string(data: bytes, offset: int) -> tuple[bytes, int]`
  - Raises `CompressionError` on truncated length/payload or invalid Huffman data.
- `DynamicTable(max_size: int = 4096)`:
  - Entry overhead is 32 octets (`len(name) + len(value) + 32`, RFC 7541 §4.1).
  - Methods: `.add(name: bytes, value: bytes) -> None`, `.get(index: int) -> tuple[bytes, bytes]` (1-based), `.set_max_size(new_size: int) -> None`.
  - Evicts oldest entries FIFO when inserting or shrinking `max_size`.
  - Inserting an entry larger than `max_size` empties the table without inserting.
  - Properties: `.max_size`, `.size`, `.entries` (newest-first).
- `Encoder(max_table_size: int = 4096, use_huffman: bool = False)`:
  - `.dynamic_table: DynamicTable`
  - `.set_max_table_size(new_size: int)`: updates encoder's target max size (clamped to peer limit) and emits required dynamic table size update(s) at the start of the next encoded header block (RFC 7541 §4.2), emitting the minimum size seen followed by the final size when lowered and then raised before encoding.
  - `.encode(headers: list[tuple[bytes | str, bytes | str]], *, never_index: set[bytes | str] | None = None, indexing: str = "incremental") -> bytes`
    - `indexing` supports `"incremental"`, `"without"`, `"never"`.
    - Searches static table then dynamic table (exact `(name, value)` match first; otherwise name match) to emit canonical RFC 7541 representations matching Appendix C.3–C.6.
- `Decoder(max_table_size: int = 4096)`:
  - `.dynamic_table: DynamicTable`
  - `.max_allowed_table_size: int`
  - `.set_max_allowed_table_size(new_cap: int)`: updates the allowed cap and shrinks the dynamic table if needed.
  - `.decode(block: bytes) -> list[tuple[str, str]]` (decoded with `latin-1` for lossless octet mapping)
  - `.decode_raw(block: bytes) -> list[tuple[bytes, bytes]]`
  - Enforces RFC 7541 §4.2 (dynamic table size updates only allowed at the start of a header block, and never exceeding `max_allowed_table_size`), rejects index `0` and out-of-range indices with `CompressionError`.

### 4. Binary Frames (`h2proto/frames.py`)
- `FrameType(IntEnum)`: `DATA=0`, `HEADERS=1`, `PRIORITY=2`, `RST_STREAM=3`, `SETTINGS=4`, `PUSH_PROMISE=5`, `PING=6`, `GOAWAY=7`, `WINDOW_UPDATE=8`, `CONTINUATION=9`.
- `SettingId(IntEnum)`: `HEADER_TABLE_SIZE=1`, `ENABLE_PUSH=2`, `MAX_CONCURRENT_STREAMS=3`, `INITIAL_WINDOW_SIZE=4`, `MAX_FRAME_SIZE=5`, `MAX_HEADER_LIST_SIZE=6`.
- Flag constants: `FLAG_END_STREAM=0x1`, `FLAG_ACK=0x1`, `FLAG_END_HEADERS=0x4`, `FLAG_PADDED=0x8`, `FLAG_PRIORITY=0x20`.
- `Frame(frame_type: int, flags: int, stream_id: int, payload: bytes)`.
- `parse_frame(data: bytes, offset: int = 0, max_frame_size: int = 16384) -> tuple[Frame, int]`
  - Raises `IncompleteFrameError` if fewer than 9 bytes or full frame payload remain.
  - Raises `H2ConnectionError(ErrorCode.FRAME_SIZE_ERROR)` if frame length exceeds `max_frame_size`.
  - Masks off the reserved top bit of `stream_id`.
- `serialize_frame(frame: Frame) -> bytes`
- Validates frame-type constraints (stream ID zero/non-zero rules, payload sizes, padding bounds, `PRIORITY` self-dependency, `SETTINGS` parameter bounds, `WINDOW_UPDATE` zero increment — raising `H2ConnectionError(ErrorCode.PROTOCOL_ERROR)` on stream 0 and `H2StreamError(ErrorCode.PROTOCOL_ERROR, stream_id)` on stream > 0).
- Unknown frame types are preserved without error (subject to `CONTINUATION` rules in `H2Connection`).

### 5. Stream & Flow-Control State Machine (`h2proto/conn.py`)
- Constants re-exported from `h2proto`: `DEFAULT_INITIAL_WINDOW_SIZE = 65535`, `MAX_WINDOW_SIZE = 0x7FFFFFFF`.
- `StreamState(Enum)`: `IDLE`, `RESERVED_LOCAL`, `RESERVED_REMOTE`, `OPEN`, `HALF_CLOSED_LOCAL`, `HALF_CLOSED_REMOTE`, `CLOSED`.
- Event dataclasses: `HeadersReceived`, `DataReceived`, `StreamReset`, `SettingsChanged`, `PingReceived`, `GoAwayReceived`, `WindowUpdated`.
- `H2Connection(role: str = "server")`:
  - Attributes: `.streams: dict[int, Stream]`, `.local_window: int`, `.remote_window: int`, `.goaway_received: bool`, `.last_goaway_stream_id: int | None`.
  - `receive_frame(frame: Frame) -> list[object]`
  - `receive_bytes(data: bytes) -> list[object]`
  - `data_to_send() -> bytes`
  - Outbound builders: `send_headers(stream_id, headers, end_stream=False, max_frame_size=None)`, `send_data(...)`, `send_settings(...)`, `send_window_update(...)`, `send_rst_stream(...)`, `send_goaway(...)`, `send_ping(...)`. `send_headers` fragments into `HEADERS` + `CONTINUATION` frames when the encoded block exceeds `max_frame_size`.
  - Tracks connection and per-stream `local_window` and `remote_window` (initial `65535`, max `2**31 - 1`).
  - Enforces RFC 7540 `HEADERS`/`CONTINUATION` reassembly (rejecting any interleaved frame with `PROTOCOL_ERROR`), unexpected `CONTINUATION`, stream ID monotonicity/parity, state transitions (`IDLE`, `OPEN`, `HALF_CLOSED_*`, `CLOSED`), `SETTINGS` ACK & `INITIAL_WINDOW_SIZE` delta (including negative stream send windows and overflow detection), `WINDOW_UPDATE` overflow/zero-increment errors, `DATA` padding flow-control accounting, `RST_STREAM`, `PING` ACK queueing, and `GOAWAY`.

## Verification

Run the provided smoke test suite (do NOT modify `tests/test_smoke.py`):

```bash
pytest tests/test_smoke.py
```
