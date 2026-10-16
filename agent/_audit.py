"""Audit evidence for sequential REST requests and correlated MCP calls.

REST requires readable, continuing snapshots and exact client/method/path
matches. MCP additionally requires the request ID and application instance.
Neither process-local trail provides durable production audit storage.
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
    """Find a refusal matching the client, method, path, and required scope."""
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


def mcp_trace(entries, client_id, tool, request_id, instance_id, decision):
    """Find the decision for this MCP call, client, tool, and process."""
    if request_id is None or not instance_id:
        return None
    matches = [entry for entry in entries or [] if isinstance(entry, dict)
               and entry.get("transport") == "mcp" and entry.get("client_id") == client_id
               and entry.get("tool") == tool and entry.get("request_id") == request_id
               and entry.get("instance_id") == instance_id]
    if len(matches) != 1:
        return None
    entry = matches[0]
    return entry if (entry.get("decision") == decision
                    and entry.get("authorized") is (decision == "AUTHORIZED")) else None
