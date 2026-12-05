import {validateWave,timeMs,WAVE_MAX_POINTS} from './analysisEventData.js';
function nextPage(body, seen){
 const p=body?.pagination;
 if(!p||typeof p.has_more!=='boolean'||(p.has_more?(typeof p.next_cursor!=='string'||!p.next_cursor||seen.has(p.next_cursor)):p.next_cursor!==null))throw Error('Invalid or unsupported pagination response.');
 if(p.has_more)seen.add(p.next_cursor);
 return p.next_cursor;
}
export async function loadHistoricalEvents({authFetch,siteId,deviceId,range,signal}){
 const q=new URLSearchParams({site_id:siteId,device_id:deviceId,limit:'200',paged:'true'});
 if(range?.from)q.set('from',range.from);if(range?.to)q.set('to',range.to);
 const rows=[],seen=new Set(),ids=new Set();let cursor=null;
 do{
  if(cursor)q.set('cursor',cursor);
  const r=await authFetch(`/api/v1/sensors/accel/events?${q}`,{signal});if(!r.ok)throw Error(`Events HTTP ${r.status}`);
  const b=await r.json();if(b.source!=='actual'||!Array.isArray(b.events)||b.events.length>200)throw Error('Invalid event catalog');
  for(const e of b.events){if(e.site_id!==siteId||e.device_id!==deviceId||!Number.isSafeInteger(e.event_id)||ids.has(e.event_id)||!Number.isFinite(timeMs(e.event_start))||!Number.isFinite(timeMs(e.event_end))||(range?.from&&timeMs(e.event_end)<timeMs(range.from))||(range?.to&&timeMs(e.event_start)>timeMs(range.to)))throw Error('Event catalog scope or duplicate mismatch');ids.add(e.event_id);rows.push(e);}
  cursor=nextPage(b,seen);if(cursor&&!b.events.length)throw Error('Empty event page');
  if(rows.length>10000||(cursor&&rows.length===10000))throw Error('Catalog exceeds 10,000 events; narrow time range.');
 }while(cursor);
 return rows;
}
export async function loadFullWaveform({event,authFetch,signal,maxRows=100000}){
 const q=new URLSearchParams({file_name:event.source_file,device_id:event.device_id,max_points:String(WAVE_MAX_POINTS),full_resolution:'true'});
 const rows=[],seen=new Set();let cursor=null,first=null,last=null;
 do{
  if(cursor)q.set('cursor',cursor);
  const r=await authFetch(`/api/v1/sensors/accel/waveform?${q}`,{signal});if(!r.ok)throw Error(`Waveform HTTP ${r.status}`);
  const b=validateWave(await r.json(),event);
  if(b.downsampling.method!=='none'||b.downsampling.stride!==1)throw Error('Downsampled waveform');
  if(!first){first=b;if(b.total_samples>maxRows)return null;}
  if(b.total_samples!==first.total_samples)throw Error('Waveform changed during retrieval');
  for(const row of b.rows){const t=timeMs(row.timestamp_utc),i=row.sample_index;if(!Number.isSafeInteger(i)||i<0||(last&&(t<last[0]||(t===last[0]&&i<=last[1]))))throw Error('Invalid or repeated sample key');last=[t,i];rows.push(row);}
  cursor=nextPage(b,seen);
  if(rows.length>first.total_samples||(cursor&&(!b.rows.length||rows.length===first.total_samples)))throw Error('Invalid waveform page count');
 }while(cursor);
 if(rows.length!==first.total_samples||rows.length===0)throw Error('Incomplete waveform');
 return {...first,rows,returned_samples:rows.length,pagination:{has_more:false,next_cursor:null}};
}
