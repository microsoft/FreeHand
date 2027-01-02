import Base
import ./kernel.bend as K

law no_periodic_app_refresh:
  for full_screen: Bool
  {K.app_refresh_ms(full_screen) == 0n : Nat}

law sigwinch_disables_size_poll:
  {K.size_poll_ms(True{}) == 0n : Nat}

law no_sigwinch_keeps_size_poll:
  {K.size_poll_ms(False{}) == 500n : Nat}

law busy_frame_is_100ms:
  {K.busy_frame_ms() == 100n : Nat}

law stopped_never_redraws:
  for busy: Bool
  for slam: Bool
  for busy_due: Bool
  for has_dl: Bool
  for dl: Nat
  {K.animate_redraw(False{}, busy, slam, busy_due, has_dl, dl) == False{} : Bool}

law slam_suppresses_animate_redraw:
  for busy: Bool
  for busy_due: Bool
  for has_dl: Bool
  for dl: Nat
  {K.animate_redraw(True{}, busy, True{}, busy_due, has_dl, dl) == False{} : Bool}

law idle_without_deadline_never_redraws:
  for busy_due: Bool
  for dl: Nat
  {K.animate_redraw(True{}, False{}, False{}, busy_due, False{}, dl) == False{} : Bool}

law idle_future_deadline_waits:
  for busy_due: Bool
  for n: Nat
  {K.animate_redraw(True{}, False{}, False{}, busy_due, True{}, 1n+n) == False{} : Bool}

law idle_reached_deadline_redraws:
  for busy_due: Bool
  {K.animate_redraw(True{}, False{}, False{}, busy_due, True{}, 0n) == True{} : Bool}

law busy_due_without_slam_redraws:
  for has_dl: Bool
  for dl: Nat
  {K.animate_redraw(True{}, True{}, False{}, True{}, has_dl, dl) == True{} : Bool}

law busy_not_due_without_deadline_waits:
  for dl: Nat
  {K.animate_redraw(True{}, True{}, False{}, False{}, False{}, dl) == False{} : Bool}

law idle_notifying_blocks_indefinitely:
  for slam: Bool
  for brem: Nat
  for dl: Nat
  {K.animate_sleep_ms(True{}, False{}, slam, True{}, brem, False{}, dl) == 0n : Nat}

law stopped_notifying_blocks_indefinitely:
  for busy: Bool
  for slam: Bool
  for brem: Nat
  for has_dl: Bool
  for dl: Nat
  {K.animate_sleep_ms(False{}, busy, slam, True{}, brem, has_dl, dl) == 0n : Nat}

law busy_zero_remaining_paces_at_100ms:
  for notifies: Bool
  for has_dl: Bool
  for dl: Nat
  {K.animate_sleep_ms(True{}, True{}, False{}, notifies, 0n, has_dl, dl) == 100n : Nat}

law busy_remaining_caps_at_100ms:
  for notifies: Bool
  for has_dl: Bool
  for dl: Nat
  {K.animate_sleep_ms(True{}, True{}, False{}, notifies, 250n, has_dl, dl) == 100n : Nat}

law busy_short_remaining_preserved:
  for notifies: Bool
  for has_dl: Bool
  for dl: Nat
  {K.animate_sleep_ms(True{}, True{}, False{}, notifies, 40n, has_dl, dl) == 40n : Nat}

law idle_notifying_sleeps_exact_deadline:
  for slam: Bool
  for brem: Nat
  for n: Nat
  {K.animate_sleep_ms(True{}, False{}, slam, True{}, brem, True{}, 1n+n) == 1n+n : Nat}

law idle_legacy_polls_at_100ms:
  for slam: Bool
  for brem: Nat
  for dl: Nat
  {K.animate_sleep_ms(True{}, False{}, slam, False{}, brem, False{}, dl) == 100n : Nat}

law idle_legacy_respects_short_deadline:
  for slam: Bool
  for brem: Nat
  {K.animate_sleep_ms(True{}, False{}, slam, False{}, brem, True{}, 40n) == 40n : Nat}

law idle_legacy_caps_long_deadline_at_100ms:
  for slam: Bool
  for brem: Nat
  {K.animate_sleep_ms(True{}, False{}, slam, False{}, brem, True{}, 500n) == 100n : Nat}

law unblock_with_pending_wakes:
  {K.unblock_wake(True{}, True{}) == True{} : Bool}

law staying_blocked_does_not_wake:
  for has_pending: Bool
  {K.unblock_wake(False{}, has_pending) == False{} : Bool}

law unblock_without_pending_does_not_wake:
  {K.unblock_wake(True{}, False{}) == False{} : Bool}

law follow_folded_blocks_indefinitely:
  for has_tool: Bool
  {K.follow_sleep_ms(False{}, has_tool) == 0n : Nat}

law follow_without_tool_blocks_indefinitely:
  for expanded: Bool
  {K.follow_sleep_ms(expanded, False{}) == 0n : Nat}

law follow_active_polls_at_500ms:
  {K.follow_sleep_ms(True{}, True{}) == 500n : Nat}
