import Base
import ./kernel.bend as K

law offer_ok:
  {K.offer(True{}, True{}, True{}) == True{} : Bool}
law offer_protocol:
  {K.offer(False{}, True{}, True{}) == False{} : Bool}
law offer_tools:
  {K.offer(True{}, False{}, True{}) == False{} : Bool}
law offer_validId:
  {K.offer(True{}, True{}, False{}) == False{} : Bool}
law seal_ok:
  {K.seal(True{}, True{}, True{}, True{}, True{}) == True{} : Bool}
law seal_bound:
  {K.seal(False{}, True{}, True{}, True{}, True{}) == False{} : Bool}
law seal_gateway:
  {K.seal(True{}, False{}, True{}, True{}, True{}) == False{} : Bool}
law seal_worker:
  {K.seal(True{}, True{}, False{}, True{}, True{}) == False{} : Bool}
law seal_gpu:
  {K.seal(True{}, True{}, True{}, False{}, True{}) == False{} : Bool}
law seal_key:
  {K.seal(True{}, True{}, True{}, True{}, False{}) == False{} : Bool}
law repeat_ok:
  {K.repeat(True{}, True{}, True{}) == True{} : Bool}
law repeat_first:
  {K.repeat(False{}, True{}, True{}) == False{} : Bool}
law repeat_rotation:
  {K.repeat(True{}, False{}, True{}) == False{} : Bool}
law repeat_stale:
  {K.repeat(True{}, True{}, False{}) == False{} : Bool}
law release_ok:
  {K.release(True{}, True{}, True{}, True{}) == True{} : Bool}
law release_complete:
  {K.release(False{}, True{}, True{}, True{}) == False{} : Bool}
law release_singleId:
  {K.release(True{}, False{}, True{}, True{}) == False{} : Bool}
law release_workerReceipt:
  {K.release(True{}, True{}, False{}, True{}) == False{} : Bool}
law release_signature:
  {K.release(True{}, True{}, True{}, False{}) == False{} : Bool}
law echo_absent:
  {K.echo(False{}, False{}) == True{} : Bool}
law echo_match:
  {K.echo(True{}, True{}) == True{} : Bool}
law echo_changed:
  {K.echo(True{}, False{}) == False{} : Bool}
