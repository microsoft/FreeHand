// not Bend: Venice's HTTP/SSE binding and the NEAR inference SDK's Web API types.
import * as sdk from '@nearai/inference-sdk/node';
import gate from './gate.mjs';
import { randomBytes } from 'node:crypto';

const base = 'https://api.venice.ai/api/v1';
const version = 'near-v4', algo = 'ed25519';
const versionHeader = {'X-Venice-TEE-E2EE-Version': version};
const policy = {acceptedTcbStatuses: ['UpToDate']};
const checked = (ok, why) => { if (!ok) throw Error(why); };
const http = async (path, options) => fetch(base + path, {
  ...options, redirect: 'error', signal: AbortSignal.timeout(300000),
});
async function json(response) {
  checked(response.ok, 'HTTP ' + response.status);
  return response.json();
}
export async function models(get = http) {
  const {data} = await json(await get('/models'));
  return data.filter(({id, model_spec}) => {
    const caps = model_spec?.capabilities, protocols = caps?.e2eeProtocols;
    return gate.offer(Array.isArray(protocols) && protocols.includes(version),
      caps?.supportsFunctionCalling === true, typeof id === 'string' && /^[\w.-]{1,160}$/.test(id));
  }).map(row => row.id);
}
function evidence(row) {
  const raw = row.info.tcb_info;
  checked(row.signing_algo === algo, 'algorithm');
  return {
    appCompose: (typeof raw === 'string' ? JSON.parse(raw) : raw).app_compose,
    eventLog: row.event_log, intelQuote: row.intel_quote, nonce: row.request_nonce,
    signer: {signingAddress: row.signing_address, signingAlgo: algo},
    ...(row.report_data && {reportedQuoteData: row.report_data}),
    ...(row.tls_cert_fingerprint && {spkiFingerprint: row.tls_cert_fingerprint}),
    ...(row.signing_public_key && {signingPublicKey: row.signing_public_key}),
    ...(row.nvidia_payload && {nvidiaPayload: row.nvidia_payload}),
  };
}
export async function attest(id, get = http, api = sdk) {
  const nonce = randomBytes(32).toString('hex');
  const query = new URLSearchParams({model: id, nonce, signing_algo: algo});
  const report = await json(await get('/tee/attestation/near/4?' + query));
  const upstream = report.upstream_model;
  const bound = report.verified === true && report.protocol === version && report.nonce === nonce &&
    report.model === id && typeof upstream === 'string' && upstream.length > 0;
  checked(bound, 'binding');
  const clientBinding = {nonce};
  const gateway = await api.verifyGatewayAttestation({attestation: evidence(report.gateway_attestation), clientBinding, policy});
  const row = report.model_attestations.find(m => m.model_name === upstream);
  checked(row, 'worker');
  const worker = await api.verifyModelAttestation({attestation: evidence(row), clientBinding,
    policy: {...policy, gpuEvidence:'required'}});
  const publicKey = worker.signingPublicKey;
  checked(gate.seal(bound, gateway.tcbStatus === 'UpToDate', worker.tcbStatus === 'UpToDate',
    worker.gpuEvidence === 'verified', typeof publicKey === 'string' && !!publicKey), 'attestation');
  return {worker, upstream, modelKey: {publicKey, signingAlgo: algo}};
}
export async function prepare(body, att, api = sdk) {
  const endpointPath = '/v1/chat/completions';
  const request = new Request('https://sealed.invalid' + endpointPath, {method:'POST',
    headers:{'content-type':'application/json'}, body:JSON.stringify({...body, model:att.upstream, stream:true})});
  const sealed = await api.prepareE2eeV4Request({endpointPath, modelKey:att.modelKey, request});
  const bytes = new Uint8Array(await sealed.request.arrayBuffer());
  const envelope = JSON.parse(new TextDecoder().decode(bytes));
  checked(Object.keys(envelope).sort().join() === 'encrypted_request,model,stream' &&
    envelope.model === att.upstream && envelope.stream === true && /^(?:[0-9a-f]{2}){328,}$/i.test(envelope.encrypted_request), 'envelope');
  const headers = {...versionHeader, 'Content-Type':'application/json', 'X-Venice-Model-Id':body.model};
  for (const name of ['Signing-Algo','Model-Pub-Key','Client-Pub-Key']) {
    const value = sealed.request.headers.get('x-'+name);
    checked(value, 'header');
    headers['X-Venice-TEE-'+name] = value;
  }
  return {bytes, headers, decrypt:sealed.decryptResponse};
}
async function finish(res, id, att, sealed, get, api) {
  const echo = res.headers.get('x-venice-tee-model-pub-key');
  checked(res.ok && res.headers.get('content-type')?.startsWith('text/event-stream') &&
    res.headers.get('x-venice-tee') === 'true' &&
    gate.echo(echo !== null, echo === sealed.headers['X-Venice-TEE-Model-Pub-Key']), 'response');
  const responseBody = new Uint8Array(await res.arrayBuffer());
  const decrypted = await sealed.decrypt(new Response(responseBody, {headers:{'content-type':'text/event-stream'}}));
  const sse = await decrypted.text();
  const ids = new Set();
  let done = false, finished = false;
  for (const record of sse.replaceAll('\r\n','\n').split('\n\n')) {
    const data = record.split('\n').filter(l=>l.startsWith('data:')).map(l=>l.slice(5).trimStart()).join('\n');
    if (!data) continue;
    checked(!done, 'trailing');
    if (data.trim() === '[DONE]') { done = true; continue; }
    const chunk = JSON.parse(data);
    checked(!chunk.error, 'chunk');
    if (chunk.id) ids.add(chunk.id);
    if (chunk.choices?.[0]?.finish_reason) finished = true;
  }
  const [request_id] = ids;
  const single = ids.size === 1 && typeof request_id === 'string' && /^[\w.:-]{1,256}$/.test(request_id);
  checked(single && done && finished, 'incomplete');
  const query = new URLSearchParams({model:id, request_id, signing_algo:algo});
  const receipt = await json(await get('/tee/signature?'+query, {headers:versionHeader}));
  const kind = receipt.signature_kind;
  checked(receipt.signing_algo === algo && kind === 'provider_tee', 'receipt');
  const signature = {kind, signature:receipt.signature, signedText:receipt.text,
    signer:{signingAddress:receipt.signing_address, signingAlgo:algo}};
  // SDK returns void on success and throws on mismatched bytes, signature or signer.
  const verified = await api.verifyModelResponse({attestation:att.worker, requestBody:sealed.bytes, responseBody, signature});
  checked(gate.release(done && finished, single, kind === 'provider_tee', verified === undefined), 'verification');
  return sse;
}
export async function chat(body, token, get = http, api = sdk) {
  const id = body.model;
  checked(token && (await models(get)).includes(id), 'unsupported');
  for (let attempt=0; attempt<2; attempt++) {
    const att = await attest(id, get, api);
    const sealed = await prepare(body, att, api);
    const res = await get('/chat/completions', {method:'POST', body:sealed.bytes,
      headers:{...sealed.headers, Authorization:'Bearer '+token}});
    if (res.status === 421 && gate.repeat(attempt === 0, true,
      (await res.json()).error?.code === 'e2ee_attestation_stale')) continue;
    checked(res.ok, 'HTTP '+res.status);
    return finish(res, id, att, sealed, get, api);
  }
  throw Error('rotation');
}
