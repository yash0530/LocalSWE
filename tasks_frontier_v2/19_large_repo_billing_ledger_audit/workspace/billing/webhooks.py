"""Webhook verification, multi-step dispatch, and retry-safe event handling."""

from __future__ import annotations

import hashlib
import hmac
from typing import Any, Callable

from .idempotency import IdempotencyStore, compute_payload_fingerprint
from .models import BillingError, WebhookAction, WebhookEvent

ActionHandler = Callable[[WebhookEvent, WebhookAction], Any]


def sign_webhook_payload(secret: str, event_id: str, event_type: str, raw_body: str) -> str:
    """Compute HMAC-SHA256 hex signature for a webhook envelope."""
    message = f"{event_id}.{event_type}.{raw_body}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def verify_webhook_signature(
    secret: str,
    event_id: str,
    event_type: str,
    raw_body: str,
    signature: str,
) -> bool:
    expected = sign_webhook_payload(secret, event_id, event_type, raw_body)
    return hmac.compare_digest(expected, signature)


class WebhookProcessor:
    """Dispatches multi-action webhook events with idempotency protection."""

    def __init__(self, idempotency_store: IdempotencyStore, secret: str | None = None) -> None:
        self._store = idempotency_store
        self._secret = secret
        self._handlers: dict[str, ActionHandler] = {}
        self.processed_action_log: list[tuple[str, str]] = []

    def register_handler(self, action_type: str, handler: ActionHandler) -> None:
        self._handlers[action_type] = handler

    def _event_fingerprint(self, event: WebhookEvent) -> str:
        canonical = {
            "event_id": event.event_id,
            "event_type": event.event_type,
            "actions": [
                {"action_id": a.action_id, "action_type": a.action_type, "payload": a.payload}
                for a in event.actions
            ],
        }
        return compute_payload_fingerprint(canonical)

    def process(self, event: WebhookEvent) -> dict[str, Any]:
        """Process all actions of ``event``, returning a per-action result map.

        Re-delivering an already-completed event returns the cached result without
        re-running any handlers. Re-delivering a partially-failed event resumes
        without duplicating previously completed actions.
        """
        fingerprint = self._event_fingerprint(event)
        rec = self._store.begin(event.event_id, fingerprint)
        if rec.status == "completed":
            return {"event_id": event.event_id, "duplicate": True, "results": dict(rec.result)}

        results: dict[str, Any] = {}
        try:
            for action in event.actions:
                handler = self._handlers.get(action.action_type)
                if handler is None:
                    raise BillingError(f"no handler registered for action {action.action_type!r}")
                outcome = handler(event, action)
                results[action.action_id] = outcome
                self.processed_action_log.append((event.event_id, action.action_id))
        except Exception:
            self._store.mark_failed(event.event_id)
            raise

        self._store.mark_completed(event.event_id, dict(results))
        return {"event_id": event.event_id, "duplicate": False, "results": results}
