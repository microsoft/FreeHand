import Base

# Join two Vibe events before the shared route/claim gates. A missing,
# ambiguous or already consumed event never authorizes a delivery.
def correlate(bound: Bool, known: Bool, host: Bool, exact: Bool) -> Bool:
  bound && (known && (host && exact))

# JSON-RPC IDs are local to the issued MCP session, not the ACP process.
def fresh(scoped: Bool, issued: Bool, unused: Bool) -> Bool:
  match scoped:
    case True{}:
      issued && unused
    case False{}:
      unused

def rebuild(edited: Bool, timed_out: Bool) -> Bool:
  edited || timed_out

# Only a live prompt with the same history may consume a result in place.
# An append-only edit may preserve the entire prefix but not its revision.
def reuse(same_prefix: Bool, same_revision: Bool, attached: Bool, pending: Bool) -> Bool:
  same_prefix && (same_revision && (attached && pending))
