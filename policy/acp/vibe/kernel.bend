import Base

# Only 3.2.10 speaks the detailed dialect. The fork shares its version
# with stock, so require an independent, bilateral v1 capability as well.
def negotiate(direct: Bool, echoed: Bool, old: Bool, current: Bool) -> Bool:
  match direct echoed old current:
    case True{} True{} False{} True{}:
      True{}
    case False{} False{} True{} False{}:
      True{}
    case False{} False{} False{} True{}:
      True{}
    case _ _ _ _:
      False{}

def receipt(direct: Bool, present: Bool, exact: Bool) -> Bool:
  match direct present:
    case True{} True{}:
      exact
    case False{} False{}:
      True{}
    case _ _:
      False{}

# Shape is fixed by initialization, never inferred from the incoming call.
def details(old: Bool, id_only: Bool, full: Bool, route: Bool, args: Bool) -> Bool:
  match old:
    case True{}:
      id_only
    case False{}:
      full && (route && args)

# Stock can offer persistent choices alongside one-shot. Client-only cannot.
def options(direct: Bool, once: Bool, temporary: Bool) -> Bool:
  match direct:
    case True{}:
      once && temporary
    case False{}:
      once

# Seconds. Direct MCP has no enclosing TypeScript program. Leave time
# to retire the prompt before either limit, never to re-issue a command.
def limit(direct: Bool) -> Nat:
  match direct:
    case True{}:
      600n
    case False{}:
      60n

# Freehand adds its own question tool only for hosts which can collect answers.
def catalogue(prompt: Bool, shell: Bool, terminal: Bool) -> Bool:
  prompt && (shell || terminal)
