// not Bend: SDK integration fixtures with ephemeral signing material and an in-memory HTTP peer.
import assert from 'node:assert/strict';
import {generateKeyPairSync,sign,createHash} from 'node:crypto';
import * as sdk from '@nearai/inference-sdk/node';
import {chat} from './transport.mjs';
import gate from './gate.mjs';
import {readFileSync, existsSync} from 'node:fs';
const cases = new URL('../policy/venice/cases.json', import.meta.url);
if (existsSync(cases)) {
  for (const {fn, args, expected} of JSON.parse(readFileSync(cases, 'utf8'))) {
    assert.equal(gate[fn](...args), expected);
  }
}
const {publicKey,privateKey} = generateKeyPairSync('ed25519');
const address = publicKey.export({type:'spki',format:'der'}).subarray(-32).toString('hex');
const sha = b=>createHash('sha256').update(b).digest('hex');
const id='e2ee-fixture', model='fixture/model', token='synthetic';
const content = 'private-synthetic-marker';
const body={model:id, messages:[{role:'system',content},{role:'user',content},{role:'tool',content,tool_call_id:'a'}],
  tools:[{type:'function',function:{name:'example',description:content,parameters:{type:'object'}}}]};
const sse='data: '+JSON.stringify({id:'req',choices:[{delta:{tool_calls:[{index:0,id:'test',type:'function',function:{name:'bash',arguments:'{}'}}]},finish_reason:'tool_calls'}]})+'\n\ndata: [DONE]\n\n';
async function run(fault) {
  const posts=[], nonces=[];
  const wire='synthetic-response';
  const api={...sdk,
    verifyGatewayAttestation:async()=>({tcbStatus:'UpToDate'}),
    verifyModelAttestation:async({attestation:a,policy:p})=>{
      assert.equal(p.gpuEvidence,'required');
      return {signer:a.signer,signingPublicKey:address,tcbStatus:'UpToDate',gpuEvidence:fault==='gpu'?'not_provided':'verified'};
    },
    prepareE2eeV4Request:async options=>{
      const inner=await options.request.clone().json();
      assert.deepEqual(inner.messages,body.messages);assert.deepEqual(inner.tools,body.tools);
      const result=await sdk.prepareE2eeV4Request(options);
      if(fault!=='cipher')result.decryptResponse=async()=>new Response(fault==='partial'?sse.split('data: [DONE]')[0]:sse);
      return result;
    }};
  async function get(path,opts={}) {
    if(path!=='/chat/completions') assert.equal(opts.headers?.Authorization,undefined);
    if(path==='/models')return Response.json({data:[{id,model_spec:{capabilities:{supportsFunctionCalling:true,e2eeProtocols:[fault==='legacy'?'v1':'near-v4']}}}]});
    if(path.startsWith('/tee/attestation/')) {
      const nonce=new URL(path,'https://test.invalid').searchParams.get('nonce');
      nonces.push(nonce);
      const ev={info:{tcb_info:{}},signing_algo:'ed25519',signing_address:address,model_name:model};
      return Response.json({verified:true,model:id,protocol:'near-v4',nonce:fault==='nonce'?'bad':nonce,
        upstream_model:model,gateway_attestation:ev,model_attestations:[ev]});
    }
    if(path==='/chat/completions') {
      assert.equal(opts.headers.Authorization,'Bearer '+token);
      assert(!Buffer.from(opts.body).toString().includes(content));posts.push(opts.body);
      if(fault==='stale'||(fault==='rotate'&&posts.length===1))return Response.json({error:{code:'e2ee_attestation_stale'}},{status:421});
      return new Response(wire,{headers:{'content-type':'text/event-stream','x-venice-tee':'true',...(fault==='ok'?{}:{'x-venice-tee-model-pub-key':fault==='mismatch'?'wrong':opts.headers['X-Venice-TEE-Model-Pub-Key']})}});
    }
    assert(path.startsWith('/tee/signature?'));
    const text=`${model}:${sha(posts.at(-1))}:${sha(fault==='tamper'?'wrong':wire)}`;
    return Response.json({text,signing_algo:'ed25519',signing_address:address,signature_kind:fault==='gateway'?'gateway':'provider_tee',
      signature:sign(null,Buffer.from(fault==='signature'?'wrong':text),privateKey).toString('hex')});
  }
  if(['ok','rotate'].includes(fault))assert.equal(await chat(body,token,get,api),sse);
  else await assert.rejects(chat(body,token,get,api));
  assert.equal(posts.length,['legacy','gpu','nonce','mutant'].includes(fault)?0:['rotate','stale'].includes(fault)?2:1);
  if(posts.length===2){assert.notDeepEqual(...posts);assert.notEqual(...nonces);}
}
for(const fault of ['ok','mismatch','legacy','nonce','gpu','stale','rotate','partial','cipher','gateway','signature','tamper'])await run(fault);
const saved=gate.seal;gate.seal=()=>false;await run('mutant');gate.seal=saved;
console.log('PASS 13 SDK/transport paths');
