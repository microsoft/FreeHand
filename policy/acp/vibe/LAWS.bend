import Base
import ./kernel.bend as K

law direct:
  {K.negotiate(True{}, True{}, False{}, True{}) == True{} : Bool}
law no_downgrade:
  for old: Bool
  for current: Bool
  {K.negotiate(True{}, False{}, old, current) == False{} : Bool}
law no_unsolicited:
  for old: Bool
  for current: Bool
  {K.negotiate(False{}, True{}, old, current) == False{} : Bool}
law no_old_direct:
  {K.negotiate(True{}, True{}, True{}, False{}) == False{} : Bool}
law no_unknown:
  for direct: Bool
  for echoed: Bool
  {K.negotiate(direct, echoed, False{}, False{}) == False{} : Bool}
law stock_id:
  {K.negotiate(False{}, False{}, True{}, False{}) == True{} : Bool}
law stock_full:
  {K.negotiate(False{}, False{}, False{}, True{}) == True{} : Bool}
law no_ambiguous_version:
  for direct: Bool
  for echoed: Bool
  {K.negotiate(direct, echoed, True{}, True{}) == False{} : Bool}

law open_exact:
  {K.receipt(True{}, True{}, True{}) == True{} : Bool}
law missing_receipt:
  for exact: Bool
  {K.receipt(True{}, False{}, exact) == False{} : Bool}
law different_receipt:
  {K.receipt(True{}, True{}, False{}) == False{} : Bool}
law ordinary_open:
  for exact: Bool
  {K.receipt(False{}, False{}, exact) == True{} : Bool}
law unsolicited_receipt:
  for exact: Bool
  {K.receipt(False{}, True{}, exact) == False{} : Bool}

law id_reference:
  {K.details(True{}, True{}, False{}, False{}, False{}) == True{} : Bool}
law no_old_extension:
  for full: Bool
  for route: Bool
  for args: Bool
  {K.details(True{}, False{}, full, route, args) == False{} : Bool}
law full_reference:
  {K.details(False{}, False{}, True{}, True{}, True{}) == True{} : Bool}
law never_strip_details:
  for route: Bool
  for args: Bool
  {K.details(False{}, True{}, False{}, route, args) == False{} : Bool}
law no_partial_reference:
  for route: Bool
  for args: Bool
  {K.details(False{}, False{}, False{}, route, args) == False{} : Bool}
law no_other_route:
  for args: Bool
  {K.details(False{}, False{}, True{}, False{}, args) == False{} : Bool}
law no_substitution:
  {K.details(False{}, False{}, True{}, True{}, False{}) == False{} : Bool}

law allow_temporary:
  {K.options(True{}, True{}, True{}) == True{} : Bool}
law no_persistence:
  for once: Bool
  {K.options(True{}, once, False{}) == False{} : Bool}
law no_disguised_choice:
  for direct: Bool
  for temporary: Bool
  {K.options(direct, False{}, temporary) == False{} : Bool}
law ordinary_choice:
  for temporary: Bool
  {K.options(False{}, True{}, temporary) == True{} : Bool}

law mcp_deadline:
  {K.limit(True{}) == 600n : Nat}
law program_deadline:
  {K.limit(False{}) == 60n : Nat}

law headless_tools:
  {K.catalogue(True{}, True{}, False{}) == True{} : Bool}
law interactive_tools:
  {K.catalogue(True{}, False{}, True{}) == True{} : Bool}
law no_foreign_tools:
  {K.catalogue(True{}, False{}, False{}) == False{} : Bool}
law no_blank_prompt:
  for shell: Bool
  for terminal: Bool
  {K.catalogue(False{}, shell, terminal) == False{} : Bool}
