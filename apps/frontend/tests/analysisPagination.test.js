import test from 'node:test';import assert from 'node:assert/strict';
import {loadHistoricalEvents,loadFullWaveform} from '../src/pages/analysisPagination.js';
const event={device_id:'R1',source_file:'x.csv'};
const row=i=>({device_id:'R1',source_file:'x.csv',sample_index:i,timestamp_utc:new Date(Date.UTC(2026,11,4)+i).toISOString()});
const response=b=>({ok:true,json:async()=>b});
function wave(n,mutate=x=>x){return async url=>{const q=new URL(url,'https://test.invalid').searchParams;assert.equal(q.get('full_resolution'),'true');const start=Number(q.get('cursor')||0),end=Math.min(n,start+5000);return response(mutate({source:'actual',...event,rows:Array.from({length:end-start},(_,i)=>row(start+i)),total_samples:n,returned_samples:end-start,downsampling:{method:'none',stride:1},pagination:{has_more:end<n,next_cursor:end<n?String(end):null}},start));};}
for(const n of [10000,20000,5001])test(`full waveform ${n}`,async()=>{const b=await loadFullWaveform({event,authFetch:wave(n)});assert.equal(b.rows.length,n);assert.equal(b.rows.at(-1).sample_index,n-1);});
test('reject changed total',async()=>assert.rejects(loadFullWaveform({event,authFetch:wave(10000,(b,s)=>s?{...b,total_samples:10001}:b)})));
test('reject duplicate boundary',async()=>assert.rejects(loadFullWaveform({event,authFetch:wave(10000,(b,s)=>{if(s)b.rows[0]=row(4999);return b;})})));
test('reject legacy response',async()=>assert.rejects(loadFullWaveform({event,authFetch:wave(10000,b=>{delete b.pagination;return b;})})));
test('budget rejects whole event',async()=>assert.equal(await loadFullWaveform({event,authFetch:wave(20000),maxRows:10000}),null));
test('catalog 401 events and date scope',async()=>{let calls=0;const rows=await loadHistoricalEvents({siteId:'S',deviceId:'R1',range:{from:'2026-12-04T00:00:00Z',to:'2026-12-05T00:00:00Z'},authFetch:async url=>{calls++;const q=new URL(url,'https://test.invalid').searchParams;assert.equal(q.get('from'),'2026-12-04T00:00:00Z');const start=Number(q.get('cursor')||0),end=Math.min(401,start+200);return response({source:'actual',events:Array.from({length:end-start},(_,i)=>({site_id:'S',device_id:'R1',event_id:401-start-i,event_start:'2026-12-04T00:00:00Z',event_end:'2026-12-04T00:01:00Z'})),pagination:{has_more:end<401,next_cursor:end<401?String(end):null}});}});assert.equal(rows.length,401);assert.equal(calls,3);});
