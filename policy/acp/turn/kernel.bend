import Base

# Only a host MCP permission in the active session with an allow-once option.
def route(host: Bool, bound: Bool, offered: Bool, valid: Bool) -> Bool:
  host && (bound && (offered && valid))

# 0 unchanged, 1 set with readback, 2 reject.
def plan(control: Bool, offered: Bool, current: Bool) -> Nat:
  match control offered current:
    case False{} _ _:
      0n
    case True{} False{} _:
      2n
    case True{} True{} True{}:
      0n
    case True{} True{} False{}:
      1n

def accept(stable: Bool, ended: Bool, active: Bool) -> Bool:
  stable && (ended && active)

# 0 keep, 1 replace before next message, 2 replace and continue, 3 defer.
def boundary(safe: Bool, edited: Bool, requested: Bool, used: Bool) -> Nat:
  match safe edited requested used:
    case False{} _ _ _:
      3n
    case True{} False{} _ _:
      0n
    case True{} True{} True{} False{}:
      2n
    case True{} True{} _ _:
      1n

def claim(active: Bool, ours: Bool, fresh: Bool, valid: Bool) -> Bool:
  active && (ours && (fresh && valid))
