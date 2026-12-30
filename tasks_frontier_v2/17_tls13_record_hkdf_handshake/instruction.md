# Pure-Python TLS 1.3 Key Schedule, Record Layer & Handshake State Machine

Implement and fix the pure-Python RFC 8446 TLS 1.3 library in `tls13/` using only the Python standard library (`>= 3.11`, no external crypto dependencies).

## Module Layout

- `tls13/errors.py` — `AlertDescription`, `TLSError` hierarchy (`UnexpectedMessageError`, `BadRecordMacError`, `RecordOverflowError`, `DecodeError`, `DecryptError`, `IllegalParameterError`, `ProtocolVersionError`, `DowngradeDetectedError`, `ReplayDetectedError`).
- `tls13/hkdf.py` — RFC 8446 §7.1 HKDF primitives:
  - `hkdf_extract(salt: bytes, ikm: bytes, hash_name: str = "sha256") -> bytes`
  - `hkdf_expand(prk: bytes, info: bytes, length: int, hash_name: str = "sha256") -> bytes` (raises `ValueError` for `length < 0` or `length > 255 * hash_len`)
  - `hkdf_expand_label(secret: bytes, label: bytes | str, context: bytes, length: int, hash_name: str = "sha256") -> bytes`
    - Exact `HkdfLabel` encoding: `uint16 length || opaque label<7..255> = "tls13 " + label || opaque context<0..255>`. Raises `ValueError` on invalid full-label length (`> 255`), context length (`> 255`), or output length bounds.
  - `derive_secret(secret: bytes, label: bytes | str, transcript_messages: bytes | None = None, *, transcript_hash: bytes | None = None, hash_name: str = "sha256") -> bytes` (raises `ValueError` if both `transcript_messages` and `transcript_hash` are provided or if `transcript_hash` length != digest size)
  - `derive_traffic_keys(traffic_secret: bytes, key_len: int = 16, iv_len: int = 12, hash_name: str = "sha256") -> tuple[bytes, bytes]`
  - `compute_finished_key(base_key: bytes, hash_name: str = "sha256") -> bytes`
  - `compute_verify_data(finished_key: bytes, transcript_hash: bytes, hash_name: str = "sha256") -> bytes`
  - `verify_finished(finished_key: bytes, transcript_hash: bytes, verify_data: bytes, hash_name: str = "sha256") -> bool` (constant-time via `hmac.compare_digest`).
  - `next_traffic_secret(current_secret: bytes, hash_name: str = "sha256") -> bytes` (`"traffic upd"`, empty context).
  - Support both `"sha256"` and `"sha384"`.
- `tls13/key_schedule.py` — RFC 8446 §7.1 transcript hashing & key schedule:
  - `TranscriptHash(hash_name: str = "sha256")` with `update(data: bytes)`, `digest() -> bytes`, `clone() -> TranscriptHash`, `empty_digest() -> bytes`.
  - `KeySchedule(hash_name: str = "sha256")` supporting:
    - `init_early(psk: bytes | None = None) -> bytes`
    - `derive_binder_key(external: bool = False) -> bytes` (`"ext binder"` / `"res binder"`)
    - `derive_client_early_traffic_secret(transcript_hash: bytes) -> bytes` (`"c e traffic"`)
    - `derive_early_exporter_master_secret(transcript_hash: bytes) -> bytes` (`"e exp master"`)
    - `advance_handshake(dhe_shared_secret: bytes | None = None) -> bytes` (uses `Derive-Secret(early, "derived", "")` as salt)
    - `derive_handshake_traffic_secrets(transcript_hash: bytes) -> tuple[bytes, bytes]` (`"c hs traffic"`, `"s hs traffic"`)
    - `advance_master() -> bytes` (uses `Derive-Secret(handshake, "derived", "")` as salt)
    - `derive_application_traffic_secrets(transcript_hash: bytes) -> tuple[bytes, bytes]` (`"c ap traffic"`, `"s ap traffic"`)
    - `derive_exporter_master_secret(transcript_hash: bytes) -> bytes` (`"exp master"`)
    - `derive_resumption_master_secret(transcript_hash: bytes) -> bytes` (`"res master"`)
    - `derive_resumption_psk(resumption_master_secret: bytes, ticket_nonce: bytes) -> bytes` (`"resumption"`)
    - `derive_exporter(exporter_master_secret: bytes, label: bytes | str, context: bytes, length: int) -> bytes` (RFC 8446 §7.5)
    - Enforce strict phase progression with `RuntimeError` (e.g., cannot derive handshake secrets before `advance_handshake`, cannot call `init_early`/`advance_handshake`/`advance_master` twice).
- `tls13/record.py` — RFC 8446 §5 record layer:
  - `ContentType(IntEnum)`: `INVALID=0`, `CHANGE_CIPHER_SPEC=20`, `ALERT=21`, `HANDSHAKE=22`, `APPLICATION_DATA=23`.
  - Constants: `TLS_LEGACY_RECORD_VERSION = b"\x03\x03"`, `MAX_PLAINTEXT_LENGTH = 16384`, `MAX_INNER_PLAINTEXT_LENGTH = 16385`, `MAX_CIPHERTEXT_LENGTH = 16640`, `RECORD_HEADER_SIZE = 5`.
  - `AEADProtocol` pluggable cipher interface (`key_len`, `iv_len`, `tag_len`, `seal`, `open`).
  - `HmacCtrAEAD` pure-Python authenticated cipher (`key_len=32`, `iv_len=12`, `tag_len=32`):
    - Per-record subkeys `enc_key = HMAC-SHA256(key, b"enc" + nonce)`, `mac_key = HMAC-SHA256(key, b"mac" + nonce)`.
    - CTR keystream: `HMAC-SHA256(enc_key, struct.pack("!Q", counter))` XOR plaintext (starting at `counter=0`).
    - EtM tag: `HMAC-SHA256(mac_key, struct.pack("!Q", len(aad)) + aad + struct.pack("!Q", len(ciphertext)) + ciphertext)`.
    - Constant-time MAC verification before decryption; raise `BadRecordMacError` on mismatch/truncation.
  - `compute_nonce(iv: bytes, seq: int) -> bytes`: RFC 8446 §5.3 (64-bit big-endian `seq` left-padded to `len(iv)` bytes and XORed with `iv`; raises `RecordOverflowError` if `seq < 0` or `seq > MAX_SEQUENCE_NUMBER`).
  - `encode_inner_plaintext(content_type: ContentType, payload: bytes, pad_len: int = 0) -> bytes` and `decode_inner_plaintext(inner: bytes) -> tuple[ContentType, bytes]`:
    - Only `ALERT`, `HANDSHAKE`, and `APPLICATION_DATA` are valid inner content types.
    - Reject all-zero/empty inner plaintext, invalid content types, and empty `HANDSHAKE`/`ALERT` fragments with `UnexpectedMessageError`; reject oversize payloads/inner plaintexts with `RecordOverflowError`.
  - `RecordLayer`:
    - Encrypts/decrypts TLS 1.3 `TLSCiphertext` records using header bytes as AAD, outer type `APPLICATION_DATA`, legacy version `0x0303`.
    - Validates header fields (`UnexpectedMessageError` on wrong outer type, `ProtocolVersionError` on wrong legacy version, `RecordOverflowError` on oversize ciphertext), exact record length (`DecodeError` on truncation/trailing bytes, `BadRecordMacError` when declared ciphertext is shorter than `tag_len`).
    - Increments 64-bit `seq` only on successful operations and never wraps past `2**64 - 1`.
    - `rotate_key()` updates `traffic_secret` via `next_traffic_secret`, re-derives `key`/`iv`, resets `seq = 0`, and increments `key_generation`.
    - `seal_plaintext_record` / `open_plaintext_record` for initial unprotected handshake records.
- `tls13/handshake.py` — RFC 8446 §4 handshake messages, anti-replay, and state machines:
  - Constants: `DOWNGRADE_SENTINEL_TLS12`, `DOWNGRADE_SENTINEL_TLS11`, `HRR_RANDOM`, `TLS_13_VERSION = 0x0304`.
  - Message dataclasses with deterministic `encode()` / `decode()` and exact framing (`type(1) || length(3) || body`):
    - `ClientHello`, `ServerHello`, `EncryptedExtensions`, `Certificate`, `CertificateVerify`, `Finished`, `KeyUpdate`, `NewSessionTicket`, `AlertMessage`.
  - `default_cert_sign(cert_key: bytes, transcript_hash: bytes, role: str = "server", hash_name: str = "sha256") -> bytes` and `default_cert_verify(...) -> bool` using RFC 8446 §4.4.3 context strings.
  - `AntiReplayWindow(max_age_ms=10_000, max_entries=4096, clock_skew_ms=1_000, clock=...)` with `check_and_record(ticket_id, issued_at_ms, obfuscated_ticket_age_ms, ticket_age_add_ms) -> bool`.
    - Validates unmasked ticket age against server clock within skew and max age before recording a digest of `ticket_id`.
    - Evicts expired entries and enforces `max_entries` cap without letting invalid tickets pollute the cache.
  - `HandshakeState` enum and guarded `ClientHandshake` / `ServerHandshake` state machines:
    - Exact transcript hash updates in RFC 8446 order (server `Finished` verified before hashing into transcript for app secrets; client `Finished` verified before hashing into transcript for resumption master secret).
    - RFC 8446 §4.1.3 downgrade sentinel checks in `ServerHello.random` (`DowngradeDetectedError`), wrong `selected_version` (`ProtocolVersionError`), and `HRR_RANDOM` (`UnexpectedMessageError`).
    - Constant-time `Finished`, `CertificateVerify`, and 0-RTT PSK binder verification (raising `DecryptError` on mismatch).
    - `KeyUpdate` handling: only valid in `CONNECTED`; validates `update_requested in (0, 1)` (`IllegalParameterError` on invalid value, `DecodeError` on malformed frame length); sender encrypts `KeyUpdate` under the current write key and then rotates write key; receiver rotates read key (and if `update_requested == 1`, emits a `KeyUpdate(update_requested=False)` encrypted under current write key and then rotates write key).
    - `NewSessionTicket` issuance and consumption in `CONNECTED`.
    - Optional 0-RTT PSK binder verification and `AntiReplayWindow` enforcement.
    - Fatal transition to `CLOSED` on any error or fatal/close alert.
    - Strict rejection of out-of-order, duplicate, or premature messages (e.g., `Finished` before `CertificateVerify`, `ClientHello` after `CONNECTED`, `ApplicationData` before `CONNECTED`, `KeyUpdate` before `CONNECTED`).

## Smoke Test

Run:
```bash
pytest tests/test_smoke.py
```

Do not modify `tests/test_smoke.py`.
