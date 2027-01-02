import Base

def offer(protocol: Bool, tools: Bool, validId: Bool) -> Bool:
  protocol && (tools && (validId))

def seal(bound: Bool, gateway: Bool, worker: Bool, gpu: Bool, key: Bool) -> Bool:
  bound && (gateway && (worker && (gpu && (key))))

def repeat(first: Bool, rotation: Bool, stale: Bool) -> Bool:
  first && (rotation && (stale))

def release(complete: Bool, singleId: Bool, workerReceipt: Bool, signature: Bool) -> Bool:
  complete && (singleId && (workerReceipt && (signature)))

# An optional HTTP echo never replaces the mandatory authenticated stream and signed receipt.
def echo(present: Bool, equal: Bool) -> Bool:
  match present:
    case True{}: equal
    case False{}: True{}
