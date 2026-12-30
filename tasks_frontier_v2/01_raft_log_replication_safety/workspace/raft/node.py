from __future__ import annotations

import random
from typing import Any

from .log import RaftLog
from .state_machine import KVStateMachine
from .storage import Storage
from .types import (
    AppendEntriesArgs,
    AppendEntriesReply,
    LogEntry,
    Message,
    PersistentState,
    RequestVoteArgs,
    RequestVoteReply,
    Role,
)


class RaftNode:
    """Discrete-event implementation of a Raft consensus node."""

    def __init__(
        self,
        node_id: str,
        peers: list[str],
        storage: Storage | None = None,
        rng: random.Random | None = None,
        election_timeout_range: tuple[int, int] = (10, 20),
        heartbeat_interval: int = 3,
    ) -> None:
        self.node_id: str = node_id
        self.peers: list[str] = [p for p in peers if p != node_id]
        self.all_nodes: list[str] = [node_id] + list(self.peers)
        self.storage: Storage = storage if storage is not None else Storage()
        self.rng: random.Random = rng if rng is not None else random.Random(node_id)
        self.election_timeout_range = election_timeout_range
        self.heartbeat_interval = heartbeat_interval

        # Persistent state (loaded from storage)
        persisted = self.storage.load()
        self.current_term: int = persisted.current_term
        self.voted_for: str | None = persisted.voted_for
        self.log: RaftLog = RaftLog(persisted.log)

        # Volatile state on all servers
        self.role: Role = Role.FOLLOWER
        self.leader_id: str | None = None
        self.commit_index: int = 0
        self.last_applied: int = 0
        self.state_machine: KVStateMachine = KVStateMachine()

        # Volatile state on leaders
        self.next_index: dict[str, int] = {}
        self.match_index: dict[str, int] = {}

        # Election & heartbeat timers (in discrete ticks)
        self._election_elapsed: int = 0
        self._election_timeout: int = self._pick_election_timeout()
        self._heartbeat_elapsed: int = 0
        self._votes_received: set[str] = set()

        # Crash flag & outgoing message buffer
        self.crashed: bool = False
        self._outbox: list[Message] = []

    @property
    def majority(self) -> int:
        return (len(self.all_nodes) // 2) + 1

    def _pick_election_timeout(self) -> int:
        lo, hi = self.election_timeout_range
        return self.rng.randint(lo, hi)

    def _persist(self) -> None:
        self.storage.save(
            PersistentState(
                current_term=self.current_term,
                voted_for=self.voted_for,
                log=self.log.entries_list(),
            )
        )

    def _emit(self, dst: str, payload: Any) -> None:
        self._outbox.append(Message(src=self.node_id, dst=dst, payload=payload))

    def drain_outbox(self) -> list[Message]:
        msgs = self._outbox
        self._outbox = []
        return msgs

    def _become_follower(self, term: int, leader_id: str | None = None) -> None:
        term_changed = term > self.current_term
        if term_changed:
            self.current_term = term
            self.voted_for = None
        self.role = Role.FOLLOWER
        self.leader_id = leader_id
        self._votes_received.clear()
        self._election_elapsed = 0
        self._election_timeout = self._pick_election_timeout()
        if term_changed:
            self._persist()

    def _start_election(self) -> None:
        self.current_term += 1
        self.role = Role.CANDIDATE
        self.voted_for = self.node_id
        self.leader_id = None
        self._votes_received = {self.node_id}
        self._election_elapsed = 0
        self._election_timeout = self._pick_election_timeout()
        self._persist()

        args = RequestVoteArgs(
            term=self.current_term,
            candidate_id=self.node_id,
            last_log_index=self.log.last_index,
            last_log_term=self.log.last_term,
        )
        for peer in self.peers:
            self._emit(peer, args)

        if len(self._votes_received) >= self.majority:
            self._become_leader()

    def _become_leader(self) -> None:
        self.role = Role.LEADER
        self.leader_id = self.node_id
        self._heartbeat_elapsed = 0
        next_idx = self.log.last_index + 1
        self.next_index = {peer: next_idx for peer in self.peers}
        self.match_index = {peer: 0 for peer in self.peers}
        self._broadcast_append_entries()

    def _broadcast_append_entries(self) -> None:
        for peer in self.peers:
            self._send_append_entries(peer)

    def _send_append_entries(self, peer: str) -> None:
        next_idx = self.next_index.get(peer, self.log.last_index + 1)
        if next_idx < 1:
            next_idx = 1
        prev_idx = next_idx - 1
        prev_term = self.log.term_at(prev_idx)
        entries = self.log.slice_from(next_idx)
        args = AppendEntriesArgs(
            term=self.current_term,
            leader_id=self.node_id,
            prev_log_index=prev_idx,
            prev_log_term=prev_term,
            entries=entries,
            leader_commit=self.commit_index,
        )
        self._emit(peer, args)

    def _advance_commit_index(self) -> None:
        if self.role != Role.LEADER:
            return
        for n in range(self.log.last_index, self.commit_index, -1):
            count = 1  # self
            for peer in self.peers:
                if self.match_index.get(peer, 0) >= n:
                    count += 1
            if count >= self.majority:
                self.commit_index = n
                self._apply_committed()
                break

    def _apply_committed(self) -> None:
        while self.last_applied < self.commit_index:
            next_idx = self.last_applied + 1
            entry = self.log.entry_at(next_idx)
            if entry is None:
                break
            self.state_machine.apply(entry)
            self.last_applied = next_idx

    def propose(self, command: Any) -> LogEntry | None:
        """Append a client command if this node is the leader."""
        if self.crashed or self.role != Role.LEADER:
            return None
        entry = self.log.append(self.current_term, command)
        self._persist()
        self._broadcast_append_entries()
        if self.majority == 1:
            self._advance_commit_index()
        return entry

    def tick(self) -> list[Message]:
        """Advance logical time by one tick and return newly emitted RPC messages."""
        if self.crashed:
            return []
        if self.role == Role.LEADER:
            self._heartbeat_elapsed += 1
            if self._heartbeat_elapsed >= self.heartbeat_interval:
                self._heartbeat_elapsed = 0
                self._broadcast_append_entries()
        else:
            self._election_elapsed += 1
            if self._election_elapsed >= self._election_timeout:
                self._start_election()
        return self.drain_outbox()

    def handle_message(self, msg: Message) -> list[Message]:
        """Process a single incoming RPC message and return newly emitted replies/RPCs."""
        if self.crashed:
            return []
        payload = msg.payload
        if isinstance(payload, RequestVoteArgs):
            self._handle_request_vote(msg.src, payload)
        elif isinstance(payload, RequestVoteReply):
            self._handle_request_vote_reply(msg.src, payload)
        elif isinstance(payload, AppendEntriesArgs):
            self._handle_append_entries(msg.src, payload)
        elif isinstance(payload, AppendEntriesReply):
            self._handle_append_entries_reply(msg.src, payload)
        return self.drain_outbox()

    def _handle_request_vote(self, src: str, args: RequestVoteArgs) -> None:
        if args.term < self.current_term:
            self._emit(src, RequestVoteReply(term=self.current_term, vote_granted=False))
            return

        if args.term > self.current_term:
            self._become_follower(args.term)

        can_vote = self.voted_for is None or self.voted_for == args.candidate_id
        up_to_date = self.log.is_candidate_up_to_date(args.last_log_index, args.last_log_term)

        if can_vote and up_to_date:
            self.voted_for = args.candidate_id
            self._election_elapsed = 0
            self._election_timeout = self._pick_election_timeout()
            self._emit(src, RequestVoteReply(term=self.current_term, vote_granted=True))
        else:
            self._emit(src, RequestVoteReply(term=self.current_term, vote_granted=False))

    def _handle_request_vote_reply(self, src: str, reply: RequestVoteReply) -> None:
        if self.role != Role.CANDIDATE or reply.term != self.current_term:
            return
        if reply.vote_granted:
            self._votes_received.add(src)
            if len(self._votes_received) >= self.majority:
                self._become_leader()

    def _handle_append_entries(self, src: str, args: AppendEntriesArgs) -> None:
        if args.term < self.current_term:
            self._emit(src, AppendEntriesReply(term=self.current_term, success=False, match_index=0))
            return

        if args.term > self.current_term or self.role != Role.FOLLOWER:
            self._become_follower(args.term, leader_id=args.leader_id)
        else:
            self.leader_id = args.leader_id
            self._election_elapsed = 0
            self._election_timeout = self._pick_election_timeout()

        if not self.log.matches(args.prev_log_index, args.prev_log_term):
            self._emit(src, AppendEntriesReply(term=self.current_term, success=False, match_index=0))
            return

        if args.entries:
            self.log.truncate_from(args.prev_log_index + 1)
            for entry in args.entries:
                self.log.append_entry(entry)
            self._persist()

        if args.leader_commit > self.commit_index:
            self.commit_index = min(args.leader_commit, self.log.last_index)
            self._apply_committed()

        match_idx = args.prev_log_index + len(args.entries)
        self._emit(
            src,
            AppendEntriesReply(term=self.current_term, success=True, match_index=match_idx),
        )

    def _handle_append_entries_reply(self, src: str, reply: AppendEntriesReply) -> None:
        if self.role != Role.LEADER or reply.term != self.current_term:
            return
        if reply.success:
            if reply.match_index > self.match_index.get(src, 0):
                self.match_index[src] = reply.match_index
            if reply.match_index + 1 > self.next_index.get(src, 1):
                self.next_index[src] = reply.match_index + 1
            self._advance_commit_index()
        else:
            cur_next = self.next_index.get(src, self.log.last_index + 1)
            self.next_index[src] = max(1, cur_next - 1)

    def crash(self) -> None:
        """Crash the node, clearing volatile state and dropping queued messages."""
        self.crashed = True
        self.role = Role.FOLLOWER
        self.leader_id = None
        self.commit_index = 0
        self.last_applied = 0
        self.next_index.clear()
        self.match_index.clear()
        self._votes_received.clear()
        self._outbox.clear()
        self.state_machine = KVStateMachine()

    def restart(self) -> None:
        """Restart a crashed node from crash-safe persistent storage."""
        persisted = self.storage.load()
        self.current_term = persisted.current_term
        self.voted_for = persisted.voted_for
        self.log = RaftLog(persisted.log)
        self.role = Role.FOLLOWER
        self.leader_id = None
        self.commit_index = 0
        self.last_applied = 0
        self.next_index.clear()
        self.match_index.clear()
        self._votes_received.clear()
        self._election_elapsed = 0
        self._election_timeout = self._pick_election_timeout()
        self._heartbeat_elapsed = 0
        self.state_machine = KVStateMachine()
        self._outbox.clear()
        self.crashed = False
