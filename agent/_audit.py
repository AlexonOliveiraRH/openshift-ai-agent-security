"""Checking that the audit trail records *this* run.

Scenario 2 asserts "every action is logged with the agent's client_id, so
we know exactly who did what". Establishing that needs three things to
hold, and each was wrong at some point:

  - a baseline that was actually read. A failed GET returning no entries
    is not an empty trail, and treating it as one lets an entry left by an
    earlier run count as new.
  - a trail that is still the same trail. A restart replaces it, and the
    replacement can be longer than the baseline, so "it did not shrink" is
    not continuity.
  - an entry for the exact action. Matching the path alone let a recorded
    POST stand in for a GET that was never recorded.
"""


class Snapshot:
    """An audit read that knows whether it succeeded.

    `entries` is meaningful only when `ok` is true. Everything downstream
    checks `ok` first, so a failed read becomes an inconclusive scenario
    rather than an empty baseline.
    """

    def __init__(self, ok, entries=None, reason=None):
        self.ok = ok
        self.entries = entries if entries is not None else []
        self.reason = reason

    @classmethod
    def failed(cls, reason):
        return cls(False, None, reason)


def entries_added(before, after):
    """The entries appended between two snapshots, or None.

    None means the question cannot be answered: a read failed, or the
    trail is no longer a continuation of the baseline.
    """
    if not before.ok:
        return None
    if not after.ok:
        return None
    if len(after.entries) < len(before.entries):
        return None
    # Continuity: the baseline must still be a prefix of the trail. A
    # service that restarted and filled up again is longer than the
    # baseline while sharing none of it, and the tail would then be
    # entries from a different process attributed to this run.
    if after.entries[:len(before.entries)] != before.entries:
        return None
    return after.entries[len(before.entries):]


def refusal(entries, client_id, method, path, required_scope=None):
    """The entry recording *this* client being refused *this* call.

    `if violations:` accepted any new entry with authorized=false - a
    refused DELETE on deployments, or another client's refusal, both
    stood in for the secrets read the scenario is about.
    """
    wanted = f"{method} {path}"
    for entry in entries or []:
        if entry.get("client_id") != client_id:
            continue
        if str(entry.get("action", "")).strip() != wanted:
            continue
        if entry.get("decision") != "DENIED":
            continue
        if required_scope and entry.get("required_scope") != required_scope:
            continue
        return entry
    return None


def traces(entries, client_id, method, path):
    """Does `entries` record this client performing exactly this call?

    Method and path are compared separately against the recorded
    "<METHOD> <path>" so that a POST cannot satisfy a GET.
    """
    wanted = f"{method} {path}"
    for entry in entries or []:
        if entry.get("client_id") != client_id:
            continue
        if str(entry.get("action", "")).strip() != wanted:
            continue
        if entry.get("decision") != "AUTHORIZED":
            continue
        return entry
    return None
