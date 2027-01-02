// not Bend: public API smoke check, no credential, no completion request.
import {models, attest, prepare} from './transport.mjs';
const id = (await models())[0];
const att = await attest(id);
const req = await prepare({model:id,messages:[{role:'user',content:'test'}]},att);
console.log(id,att.worker.tcbStatus,att.worker.gpuEvidence,req.bytes.length);
