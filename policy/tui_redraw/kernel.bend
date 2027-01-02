import Base

# Periodic Application refresh_interval in milliseconds; 0 means disabled (None).
# Both full-screen and inline inputs are event-driven so idle sessions spend zero CPU.
def app_refresh_ms(full_screen: Bool) -> Nat:
  Bool.pick(Nat, full_screen, 0n, 0n)

# Terminal size polling interval in milliseconds; 0 means disabled when POSIX SIGWINCH applies.
def size_poll_ms(has_sigwinch: Bool) -> Nat:
  Bool.pick(Nat, has_sigwinch, 0n, 500n)

# Busy activity animation frame period in milliseconds (10 FPS, matching ~9 char/s shimmer).
def busy_frame_ms() -> Nat:
  100n

# Whether the animator thread should invalidate the prompt right now.
# Never redraws when stopped, during a context-bar slam, or while idle without a due deadline.
def animate_redraw(running: Bool, busy: Bool, slam: Bool, busy_due: Bool,
                   has_deadline: Bool, deadline_ms: Nat) -> Bool:
  active_busy = busy && busy_due
  deadline_due = has_deadline && Nat.is_eq(deadline_ms, 0n)
  running && (Bool.not(slam) && (active_busy || deadline_due))

def min_nat(+a: Nat, +b: Nat) -> Nat:
  Bool.pick(Nat, Nat.is_lt(a, b), a, b)

def busy_wait_ms(remaining_ms: Nat) -> Nat:
  match remaining_ms:
    case 0n:
      100n
    case 1n+rem:
      min_nat(1n+rem, 100n)

# Milliseconds for the animator thread to wait on its wake event; 0 means block indefinitely (None).
# Notifying hosts block with zero wakeups while idle; legacy hosts poll at most 100 ms without redrawing.
def animate_sleep_ms(running: Bool, busy: Bool, slam: Bool, +notifies: Bool,
                     busy_remaining_ms: Nat, has_deadline: Bool, +deadline_ms: Nat) -> Nat:
  +idle_poll = Bool.pick(Nat, notifies, 0n, 100n)
  bounded = Bool.pick(Nat, notifies, deadline_ms, min_nat(deadline_ms, 100n))
  with_deadline = Bool.pick(Nat, Nat.is_gt(deadline_ms, 0n), bounded, idle_poll)
  idle_wait = Bool.pick(Nat, has_deadline, with_deadline, idle_poll)
  active = busy && Bool.not(slam)
  running_wait = Bool.pick(Nat, active, busy_wait_ms(busy_remaining_ms), idle_wait)
  Bool.pick(Nat, running, running_wait, idle_poll)

# Whether leaving a blocking mode (search or an open question) must wake the animator to arm
# any deferred question deadline that could not be scheduled while blocked.
def unblock_wake(unblocked: Bool, has_pending: Bool) -> Bool:
  unblocked && has_pending

# Milliseconds for follow_output to wait before refreshing live command output; 0 means block indefinitely.
def follow_sleep_ms(expanded: Bool, has_tool_file: Bool) -> Nat:
  Bool.pick(Nat, expanded && has_tool_file, 500n, 0n)
