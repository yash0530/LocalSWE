# Task: Binary RPC / TLV Wire Protocol Codec, Streaming Decoder & Fair Connection Pool

## Objective
Fix and harden the multi-file Python binary RPC/TLV wire protocol library in `wireproto/` so that it strictly enforces canonical wire encoding, frame integrity, bounded decompression, arbitrary-chunk incremental streaming, multiplexed flow control, error recovery vs fatal framing separation, and starvation-free connection pooling.

Pure Python >= 3.11 standard library only (`pytest` for tests).

## Repository Layout
- `wireproto/__init__.py` — public exports
- `wireproto/errors.py` — exception hierarchy
- `wireproto/varint.py` — unsigned & ZigZag signed LEB128 varints
- `wireproto/codec.py` — CRC32C, frame encoding/decoding, TLV payload codec, bounded zlib decompression
- `wireproto/stream.py` — incremental `StreamDecoder` and credit-based `MultiplexedSession`
- `wireproto/pool.py` — thread-safe fair `ConnectionPool`
- `tests/test_smoke.py` — smoke tests (**protected; do not modify**)

## Wire Specification

### 1. Varints (`wireproto/varint.py`)
- Unsigned LEB128 (`encode_uvarint(value, max_bits=64)`, `decode_uvarint(data, offset=0, max_bits=64)`):
  - Encodes integers in `[0, 2^max_bits - 1]`. Out-of-range or negative values raise `ValueError`.
  - Decoding must reject truncated inputs, non-minimal (overlong) encodings (e.g. redundant leading zero groups), and values exceeding `max_bits` by raising `VarintError` (subclass of `MalformedFrameError`).
  - `decode_uvarint` returns `(value, new_offset)`.
- Signed ZigZag LEB128 (`zigzag_encode(value)`, `zigzag_decode(raw)`, `encode_svarint(value)`, `decode_svarint(data, offset=0)`):
  - Signed 64-bit range `[-2^63, 2^63 - 1]`. Out-of-range inputs raise `ValueError` on encode.
  - Decoding enforces the same canonical minimal and 64-bit bounds as unsigned LEB128.

### 2. Frame Format & Integrity (`wireproto/codec.py`)
- CRC-32C (Castagnoli, reflected polynomial `0x82F63B78`, standard vector `crc32c(b"123456789") == 0xE3069283`). `crc32c(data, initial=0)` supports incremental computation.
- Header (16 bytes, big-endian `!2sBBBBHII`):
  1. `magic` (2 bytes): `b"WP"`
  2. `version` (1 byte): `1`
  3. `frame_type` (1 byte): `FrameType` (`DATA=1`, `HEADERS=2`, `RST_STREAM=3`, `PING=4`, `PONG=5`, `WINDOW_UPDATE=6`, `GOAWAY=7`)
  4. `flags` (1 byte): `FrameFlag` (`END_STREAM=0x01`, `COMPRESSED=0x02`, `ACK=0x04`); reserved bits (`0xF8`) must be `0`
  5. `reserved` (1 byte): must be `0`
  6. `hdr_reserved` (2 bytes): must be `0`
  7. `stream_id` (4 bytes, uint32)
  8. `length` (4 bytes, uint32): byte length of wire payload (after optional compression)
- Trailer (4 bytes, big-endian uint32): `crc32c(header + wire_payload)`.
- Total frame size: `16 + length + 4` bytes.
- Stream ID rules:
  - `PING`, `PONG`, `GOAWAY`: must have `stream_id == 0`.
  - `DATA`, `HEADERS`, `RST_STREAM`: must have `stream_id > 0`.
  - `WINDOW_UPDATE`: `stream_id >= 0` (0 for connection-level).
- Error classification:
  - `FatalFramingError`: invalid `magic`, `version`, `frame_type`, reserved flag bits, non-zero `reserved`/`hdr_reserved`, `length > max_frame_size`, or decompression failures (`DecompressionError`).
  - `MalformedFrameError`: frame header is valid and length is bounded, but payload CRC32C fails, stream ID violates frame-type rules, or payload structure (e.g. `WINDOW_UPDATE` length != 4 or delta == 0, invalid TLV) is invalid.
- Compression:
  - When `FrameFlag.COMPRESSED` is set, payload is zlib-compressed.
  - `decompress_bounded(data, max_output)` must decompress incrementally using bounded output caps so inputs that expand past `max_output` raise `DecompressionError` without allocating unbounded memory.
  - Truncated zlib streams and trailing bytes after the zlib EOF marker must raise `DecompressionError`.
- TLV codec (`TLVField(tag, value)`, `encode_tlvs(fields)`, `decode_tlvs(data, *, max_fields=1024, max_value_size=1048576)`):
  - Each field is `uvarint(tag) || uvarint(len(value)) || value`.
  - Enforces canonical varints, `max_fields`, `max_value_size`, and exact buffer bounds.

### 3. Streaming Decoder & Multiplexed Session (`wireproto/stream.py`)
- `StreamDecoder(max_frame_size=1048576, max_decompressed_size=1048576)`:
  - `feed(chunk: bytes) -> list[Frame]`: handles arbitrary chunk boundaries (including 1-byte chunks, empty chunks, and coalesced multi-frame buffers).
    - Validates the 16-byte header immediately once available (before waiting for payload bytes).
    - On `FatalFramingError`: latches the error and clears buffered state; subsequent calls to `feed()` continue raising that error until `reset()`.
    - On `MalformedFrameError`: consumes the complete malformed frame so framing stays synchronized, then raises.
  - `feed_tolerant(chunk: bytes) -> tuple[list[Frame], list[ProtocolError]]`: decodes all complete frames, recording recoverable `MalformedFrameError`s while continuing to decode subsequent valid frames; stops and latches on `FatalFramingError`.
  - `pending_bytes` property, `fatal_error: FatalFramingError | None` attribute (set when latched, cleared on `reset()`), and `reset()` method.
- `MultiplexedSession(initial_window=65536, max_concurrent_streams=128, max_frame_size=1048576, max_decompressed_size=1048576)`:
  - Out-of-order concurrent stream handling with both connection-level and per-stream credit-based flow control.
  - Exposes `conn_send_window`, `conn_recv_window`, `active_streams`, `goaway_received`, `last_stream_id`, and `stream_state(stream_id) -> StreamState`.
  - `send_data(stream_id, data, end_stream=False) -> list[Frame]`: splits payloads exceeding `max_frame_size`; raises `BackpressureError` (without mutating state) if send credit is insufficient; raises `StreamStateError` if stream is closed or `stream_id == 0`.
  - `grant_credit(stream_id, delta) -> Frame`: emits a `WINDOW_UPDATE` frame (validates `delta > 0` and uint31 window bound `<= 0x7FFFFFFF`, raising `BackpressureError` otherwise).
  - `receive_bytes(chunk: bytes) -> list[Frame]` and `receive_frame(frame: Frame) -> None`:
    - Enforces `max_concurrent_streams`, stream lifecycle states, and connection/stream receive windows.
    - Rejects `DATA` frames that exceed available receive window (and `WINDOW_UPDATE` increments that overflow `0x7FFFFFFF`) with `BackpressureError`.
    - Handles `HEADERS`, `WINDOW_UPDATE`, `RST_STREAM`, `PING` (queues `PONG` control response), and `GOAWAY`.
  - `read_stream(stream_id, max_bytes=None) -> tuple[bytes, bool]`: returns `(data, is_eof)`, replenishes connection/stream receive windows, and queues corresponding `WINDOW_UPDATE` control frames (accessible via `drain_control_frames() -> list[Frame]`).
  - `close_stream(stream_id)`: releases a closed stream slot.

### 4. Fair Connection Pool (`wireproto/pool.py`)
- `ConnectionPool(max_connections, max_queue_size=1024, max_per_tenant=None)`:
  - Thread-safe connection pool with fair per-tenant scheduling so high-volume tenants cannot starve lower-rate tenants, while preserving FIFO ordering within each tenant and enforcing `max_per_tenant` when set.
  - `request(tenant_id, request_id=None) -> str | None`: acquires a connection ID immediately if eligible, else queues the request and returns `None`. Raises `PoolExhaustedError` if the queue is full.
  - `release(conn_id) -> tuple[str, str] | None`: releases `conn_id` (raising `ValueError` for unknown/idle IDs) and, if any eligible waiter exists, immediately assigns it to the fairest eligible waiter and returns `(tenant_id, request_id)`.
  - `acquire(tenant_id, timeout=1.0) -> str`: blocking variant raising `PoolExhaustedError` on timeout or full queue.
  - `active_count`, `idle_count`, `queued_count` properties and `stats() -> dict`.

## Verification
Run the smoke tests with:
```bash
pytest tests/test_smoke.py
```
Do not modify `tests/test_smoke.py`.
