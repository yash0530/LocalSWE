from __future__ import annotations

from .hkdf import derive_secret, get_hash_func, hash_len, hkdf_expand_label, hkdf_extract


class TranscriptHash:
    """Incremental TLS 1.3 handshake transcript hash."""

    def __init__(self, hash_name: str = "sha256") -> None:
        self.hash_name = hash_name.lower()
        self._hash_fn = get_hash_func(self.hash_name)
        self._hasher = self._hash_fn()

    def update(self, data: bytes) -> None:
        self._hasher.update(data)

    def digest(self) -> bytes:
        return self._hasher.digest()

    def clone(self) -> "TranscriptHash":
        cloned = TranscriptHash(self.hash_name)
        cloned._hasher = self._hasher
        return cloned

    def empty_digest(self) -> bytes:
        return self._hash_fn(b"").digest()


class KeySchedule:
    """RFC 8446 §7.1 TLS 1.3 Key Schedule."""

    def __init__(self, hash_name: str = "sha256") -> None:
        self.hash_name = hash_name.lower()
        self._hlen = hash_len(self.hash_name)
        self.early_secret: bytes | None = None
        self.handshake_secret: bytes | None = None
        self.master_secret: bytes | None = None

    def _zeros(self) -> bytes:
        return b"\x00" * self._hlen

    def init_early(self, psk: bytes | None = None) -> bytes:
        ikm = self._zeros() if psk is None else psk
        self.early_secret = hkdf_extract(self._zeros(), ikm, self.hash_name)
        return self.early_secret

    def derive_binder_key(self, external: bool = False) -> bytes:
        if self.early_secret is None:
            raise RuntimeError("early_secret not initialized")
        label = b"ext binder" if external else b"res binder"
        return derive_secret(self.early_secret, label, b"", hash_name=self.hash_name)

    def derive_client_early_traffic_secret(self, transcript_hash: bytes) -> bytes:
        if self.early_secret is None:
            raise RuntimeError("early_secret not initialized")
        return derive_secret(self.early_secret, b"c e traffic", transcript_hash=transcript_hash, hash_name=self.hash_name)

    def derive_early_exporter_master_secret(self, transcript_hash: bytes) -> bytes:
        if self.early_secret is None:
            raise RuntimeError("early_secret not initialized")
        return derive_secret(self.early_secret, b"e exp master", transcript_hash=transcript_hash, hash_name=self.hash_name)

    def advance_handshake(self, dhe_shared_secret: bytes | None = None) -> bytes:
        if self.early_secret is None:
            self.init_early()
        ikm = self._zeros() if dhe_shared_secret is None else dhe_shared_secret
        self.handshake_secret = hkdf_extract(self.early_secret, ikm, self.hash_name)
        return self.handshake_secret

    def derive_handshake_traffic_secrets(self, transcript_hash: bytes) -> tuple[bytes, bytes]:
        if self.handshake_secret is None:
            raise RuntimeError("handshake_secret not initialized")
        c_hs = derive_secret(self.handshake_secret, b"c hs traffic", transcript_hash=transcript_hash, hash_name=self.hash_name)
        s_hs = derive_secret(self.handshake_secret, b"s hs traffic", transcript_hash=transcript_hash, hash_name=self.hash_name)
        return c_hs, s_hs

    def advance_master(self) -> bytes:
        if self.handshake_secret is None:
            raise RuntimeError("handshake_secret not initialized")
        self.master_secret = hkdf_extract(self.handshake_secret, self._zeros(), self.hash_name)
        return self.master_secret

    def derive_application_traffic_secrets(self, transcript_hash: bytes) -> tuple[bytes, bytes]:
        if self.master_secret is None:
            raise RuntimeError("master_secret not initialized")
        c_ap = derive_secret(self.master_secret, b"c ap traffic", transcript_hash=transcript_hash, hash_name=self.hash_name)
        s_ap = derive_secret(self.master_secret, b"s ap traffic", transcript_hash=transcript_hash, hash_name=self.hash_name)
        return c_ap, s_ap

    def derive_exporter_master_secret(self, transcript_hash: bytes) -> bytes:
        if self.master_secret is None:
            raise RuntimeError("master_secret not initialized")
        return derive_secret(self.master_secret, b"exp master", transcript_hash=transcript_hash, hash_name=self.hash_name)

    def derive_resumption_master_secret(self, transcript_hash: bytes) -> bytes:
        if self.master_secret is None:
            raise RuntimeError("master_secret not initialized")
        return derive_secret(self.master_secret, b"res master", transcript_hash=transcript_hash, hash_name=self.hash_name)

    def derive_resumption_psk(self, resumption_master_secret: bytes, ticket_nonce: bytes) -> bytes:
        return hkdf_expand_label(resumption_master_secret, b"resumption", b"", self._hlen, self.hash_name)

    def derive_exporter(self, exporter_master_secret: bytes, label: bytes | str, context: bytes, length: int) -> bytes:
        return hkdf_expand_label(exporter_master_secret, label, context, length, self.hash_name)
