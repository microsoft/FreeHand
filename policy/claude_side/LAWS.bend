import Base
import ./kernel.bend as K

law live_snapshot:
  {K.native(True{}, True{}, False{}) == True{} : Bool}
law absent_client:
  for same: Bool
  for busy: Bool
  {K.native(False{}, same, busy) == False{} : Bool}
law stale_snapshot:
  for busy: Bool
  {K.native(True{}, False{}, busy) == False{} : Bool}
law one_native_question:
  {K.native(True{}, True{}, True{}) == False{} : Bool}

law manual_cold_start:
  {K.replay(False{}, True{}, False{}) == True{} : Bool}
law no_automatic_replay:
  for unavailable: Bool
  for stopped: Bool
  {K.replay(True{}, unavailable, stopped) == False{} : Bool}
law never_double_send:
  for stopped: Bool
  {K.replay(False{}, False{}, stopped) == False{} : Bool}
law cancelled_before_replay:
  {K.replay(False{}, True{}, True{}) == False{} : Bool}

law manual_without_meter:
  for known: Bool
  {K.meter_ok(False{}, known) == True{} : Bool}
law suggestions_need_meter:
  for known: Bool
  {K.meter_ok(True{}, known) == known : Bool}

law complete_reply:
  {K.usable(True{}, False{}, False{}) == True{} : Bool}
law no_reply:
  for synthetic: Bool
  for unfinished: Bool
  {K.usable(False{}, synthetic, unfinished) == False{} : Bool}
law no_placeholder:
  for unfinished: Bool
  {K.usable(True{}, True{}, unfinished) == False{} : Bool}
law no_partial_suggestion:
  {K.usable(True{}, False{}, True{}) == False{} : Bool}

law pending_note:
  {K.detach(True{}, True{}) == True{} : Bool}
law edited_note:
  {K.detach(True{}, False{}) == False{} : Bool}
law no_recorded_note:
  for identical: Bool
  {K.detach(False{}, identical) == False{} : Bool}
