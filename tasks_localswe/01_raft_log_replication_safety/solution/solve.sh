#!/usr/bin/env bash
set -euo pipefail

python3 - <<'PY'
from pathlib import Path

log_path = Path("raft/log.py")
log_src = log_path.read_text()
old_cmp = """    def is_candidate_up_to_date(self, candidate_last_index: int, candidate_last_term: int) -> bool:
        return candidate_last_index >= self.last_index"""
new_cmp = """    def is_candidate_up_to_date(self, candidate_last_index: int, candidate_last_term: int) -> bool:
        my_last_term = self.last_term
        if candidate_last_term != my_last_term:
            return candidate_last_term > my_last_term
        return candidate_last_index >= self.last_index"""
assert old_cmp in log_src, "expected target in raft/log.py not found"
log_path.write_text(log_src.replace(old_cmp, new_cmp, 1))

node_path = Path("raft/node.py")
src = node_path.read_text()

replacements = [
    (
        """        for n in range(self.log.last_index, self.commit_index, -1):
            count = 1  # self
            for peer in self.peers:
                if self.match_index.get(peer, 0) >= n:
                    count += 1
            if count >= self.majority:
                self.commit_index = n
                self._apply_committed()
                break""",
        """        for n in range(self.log.last_index, self.commit_index, -1):
            if self.log.term_at(n) != self.current_term:
                continue
            count = 1  # self
            for peer in self.peers:
                if self.match_index.get(peer, 0) >= n:
                    count += 1
            if count >= self.majority:
                self.commit_index = n
                self._apply_committed()
                break""",
    ),
    (
        """        if can_vote and up_to_date:
            self.voted_for = args.candidate_id
            self._election_elapsed = 0
            self._election_timeout = self._pick_election_timeout()
            self._emit(src, RequestVoteReply(term=self.current_term, vote_granted=True))""",
        """        if can_vote and up_to_date:
            self.voted_for = args.candidate_id
            self._persist()
            self._election_elapsed = 0
            self._election_timeout = self._pick_election_timeout()
            self._emit(src, RequestVoteReply(term=self.current_term, vote_granted=True))""",
    ),
    (
        """    def _handle_request_vote_reply(self, src: str, reply: RequestVoteReply) -> None:
        if self.role != Role.CANDIDATE or reply.term != self.current_term:
            return""",
        """    def _handle_request_vote_reply(self, src: str, reply: RequestVoteReply) -> None:
        if reply.term > self.current_term:
            self._become_follower(reply.term)
            return
        if self.role != Role.CANDIDATE or reply.term != self.current_term:
            return""",
    ),
    (
        """        if args.entries:
            self.log.truncate_from(args.prev_log_index + 1)
            for entry in args.entries:
                self.log.append_entry(entry)
            self._persist()

        if args.leader_commit > self.commit_index:
            self.commit_index = min(args.leader_commit, self.log.last_index)
            self._apply_committed()""",
        """        modified = False
        for offset, entry in enumerate(args.entries):
            idx = args.prev_log_index + 1 + offset
            existing = self.log.entry_at(idx)
            if existing is not None:
                if existing.term != entry.term:
                    self.log.truncate_from(idx)
                    self.log.append_entry(entry)
                    modified = True
            else:
                self.log.append_entry(entry)
                modified = True
        if modified:
            self._persist()

        last_new_index = args.prev_log_index + len(args.entries)
        if args.leader_commit > self.commit_index:
            new_commit = min(args.leader_commit, last_new_index)
            if new_commit > self.commit_index:
                self.commit_index = new_commit
                self._apply_committed()""",
    ),
    (
        """    def _handle_append_entries_reply(self, src: str, reply: AppendEntriesReply) -> None:
        if self.role != Role.LEADER or reply.term != self.current_term:
            return""",
        """    def _handle_append_entries_reply(self, src: str, reply: AppendEntriesReply) -> None:
        if reply.term > self.current_term:
            self._become_follower(reply.term)
            return
        if self.role != Role.LEADER or reply.term != self.current_term:
            return""",
    ),
]

for old, new in replacements:
    assert old in src, f"expected snippet not found in raft/node.py:\n{old}"
    src = src.replace(old, new, 1)

node_path.write_text(src)
PY
