import Base

# Side questions may read only the SDK conversation represented by the caller's snapshot.
def native(connected: Bool, same: Bool, busy: Bool) -> Bool:
  connected && (same && Bool.not(busy))

# Only a pre-dispatch refusal allows a fresh, potentially uncached, manual request.
def replay(automatic: Bool, unavailable: Bool, stopped: Bool) -> Bool:
  Bool.not(automatic) && (unavailable && Bool.not(stopped))

def meter_ok(automatic: Bool, known: Bool) -> Bool:
  Bool.not(automatic) || known

# The CLI can return a synthetic error as ordinary response text.
def usable(answer: Bool, synthetic: Bool, unfinished: Bool) -> Bool:
  answer && Bool.not(synthetic || unfinished)

# A note just appended by Freehand belongs in the side prompt, not the SDK's already-sent history.
def detach(recorded: Bool, identical: Bool) -> Bool:
  recorded && identical
