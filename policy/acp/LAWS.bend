import Base
import ./kernel.bend as K

law accept:
  {K.correlate(True{}, True{}, True{}, True{}) == True{} : Bool}
law wrong_session:
  for known: Bool
  for host: Bool
  for exact: Bool
  {K.correlate(False{}, known, host, exact) == False{} : Bool}
law unknown_or_consumed:
  for host: Bool
  for exact: Bool
  {K.correlate(True{}, False{}, host, exact) == False{} : Bool}
law not_host:
  for exact: Bool
  {K.correlate(True{}, True{}, False{}, exact) == False{} : Bool}
law conflict:
  {K.correlate(True{}, True{}, True{}, False{}) == False{} : Bool}

law new_scope:
  {K.fresh(True{}, True{}, True{}) == True{} : Bool}
law missing_scope:
  for unused: Bool
  {K.fresh(True{}, False{}, unused) == False{} : Bool}
law same_scope_replay:
  {K.fresh(True{}, True{}, False{}) == False{} : Bool}
law legacy_scope:
  for issued: Bool
  for unused: Bool
  {K.fresh(False{}, issued, unused) == unused : Bool}
law cancel_timeout:
  for edited: Bool
  {K.rebuild(edited, True{}) == True{} : Bool}
law ordinary_boundary:
  for edited: Bool
  {K.rebuild(edited, False{}) == edited : Bool}

law warm_result:
  {K.reuse(True{}, True{}, True{}, True{}) == True{} : Bool}
law edited_prefix:
  for same_revision: Bool
  for attached: Bool
  for pending: Bool
  {K.reuse(False{}, same_revision, attached, pending) == False{} : Bool}
law appended_edit:
  for attached: Bool
  for pending: Bool
  {K.reuse(True{}, False{}, attached, pending) == False{} : Bool}
law retired_prompt:
  for pending: Bool
  {K.reuse(True{}, True{}, False{}, pending) == False{} : Bool}
law terminal_delivery:
  {K.reuse(True{}, True{}, True{}, False{}) == False{} : Bool}
