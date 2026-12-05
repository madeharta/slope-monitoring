import { finite, timeMs, ppvSeries } from './analysisEventData.js';
import {loadFullWaveform} from './analysisPagination.js';
const axes=['x','y','z'];
// Conditional relative motion estimate, never geodetic displacement.
// A quiet initial interval is a screening heuristic, not proof of rest.
// Break at index gaps, duplicate/reset timestamps and implausible intervals.
// No assumption of 1 kHz; nominal interval comes only from adjacent indices.
export function splitRecording(rows,prefix=null){
 const valid=r=>finite(timeMs(r?.timestamp_utc))&&(!prefix||Number.isSafeInteger(r?.sample_index))&&(!prefix||axes.every(x=>finite(r[`${prefix}_${x}_mps2`])));
 const steps=[];
 for(let i=1;i<rows.length;i++)if(valid(rows[i-1])&&valid(rows[i])&&Number.isSafeInteger(rows[i-1].sample_index)&&Number.isSafeInteger(rows[i].sample_index)&&rows[i].sample_index===rows[i-1].sample_index+1){const dt=timeMs(rows[i].timestamp_utc)-timeMs(rows[i-1].timestamp_utc);if(dt>0)steps.push(dt);}
 steps.sort((a,b)=>a-b);const nominal=steps[Math.floor(steps.length/2)];
 const segments=[];let current=[];
 const flush=()=>{if(current.length)segments.push(current);current=[];};
 for(const r of rows){
  if(!valid(r)){flush();continue;}
  if(current.length){const prev=current.at(-1),dt=timeMs(r.timestamp_utc)-timeMs(prev.timestamp_utc);if(!Number.isSafeInteger(prev.sample_index)||!Number.isSafeInteger(r.sample_index)||r.sample_index!==prev.sample_index+1||!finite(nominal)||dt<nominal*.5||dt>nominal*1.5)flush();}
  current.push(r);
 }flush();return {segments,nominalMs:nominal??null};
}
// A narrowly scoped timing repair for the observed 1 ms cadence. Raw rows are never mutated.
// A 2 ms / 0 ms pair is eligible only when bracketed by three normal intervals on each side.
// This is an inferred time coordinate, not a verified firmware timestamp correction.
export function prepareMotionTiming(rows,prefix){
 const valid=r=>Number.isSafeInteger(r?.sample_index)&&finite(timeMs(r.timestamp_utc))&&axes.every(x=>finite(r[`${prefix}_${x}_mps2`]));
 const step=i=>i>0&&i<rows.length&&valid(rows[i-1])&&valid(rows[i])&&rows[i].sample_index===rows[i-1].sample_index+1?timeMs(rows[i].timestamp_utc)-timeMs(rows[i-1].timestamp_utc):NaN;
 const normal=i=>step(i)===1;
 const cadence=splitRecording(rows,prefix).nominalMs;
 let start=0;const repaired=[];
 if(cadence===1&&rows[0]?.sample_index===0&&step(1)===0&&[2,3,4,5].every(normal))start=1;
 const output=rows.slice(start);
 if(cadence===1)for(let i=start+4;i+4<rows.length;i++){
  if(step(i)!==2||step(i+1)!==0||![i-3,i-2,i-1,i+2,i+3,i+4].every(normal))continue;
  const original=rows[i];const inferred=timeMs(rows[i-1].timestamp_utc)+1;
  output[i-start]={...original,timestamp_utc:new Date(inferred).toISOString(),original_timestamp_utc:original.timestamp_utc,timing_basis:'inferred_bracketed_1ms'};
  repaired.push(original.sample_index);
 }
 return {rows:output,omittedInitialSamples:start,repairedIndices:repaired};
}
function integrateSegment(rows,prefix,complete){
 const t=rows.map(r=>timeMs(r.timestamp_utc));
 if(t.at(-1)-t[0]>30000)return {rows:[],reason:'Recording exceeds 30-second experimental integration limit'};
 const n=t.findIndex(x=>x-t[0]>=200);
 if(n<10||n>=rows.length-1)return {rows:[],reason:'Insufficient initial 200 ms baseline'};
 const a=rows.map(r=>axes.map(x=>r[`${prefix}_${x}_mps2`]));
 const bias=axes.map((_,j)=>a.slice(0,n).reduce((s,x)=>s+x[j],0)/n);
 const noise=Math.sqrt(a.slice(0,n).reduce((s,x)=>s+x.reduce((q,v,j)=>q+(v-bias[j])**2,0),0)/n);
 const gravity=Math.hypot(...bias);
 const baseline={from:t[0],to:t[n],samples:n,center:(t[0]+t[n-1])/2,xyz:bias,noiseMps2:noise,gravityMps2:gravity};
 if(noise>0.15||Math.abs(gravity-9.80665)>0.5)return {rows:[],baseline,reason:'Initial quiet-baseline screening failed'};
 // Use a measured quiet tail only for a complete recording. No endpoint velocity
 // constraint: constant acceleration, net motion and residual bias are not identifiable
 // from the accelerometer alone. Do not fit across a gap or overlapping windows.
 const tailStart=t.findIndex(x=>x>=t.at(-1)-200);
 let correction='initial_baseline_only',endBaseline=null;
 if(complete&&tailStart>=n&&t.at(-1)-t[tailStart]>=199&&rows.length-tailStart>=10){
  const tail=a.slice(tailStart),xyz=axes.map((_,j)=>tail.reduce((sum,r)=>sum+r[j],0)/tail.length);
  const rms=Math.sqrt(tail.reduce((sum,r)=>sum+r.reduce((q,v,j)=>q+(v-xyz[j])**2,0),0)/tail.length);
  const magnitude=Math.hypot(...xyz);
  // Reject a substantial change in the baseline vector (orientation/bias ambiguity).
  if(rms<=0.15&&Math.abs(magnitude-9.80665)<=0.5&&Math.hypot(...xyz.map((v,j)=>v-bias[j]))<=0.05){
   endBaseline={from:t[tailStart],to:t.at(-1),samples:tail.length,xyz,noiseMps2:rms,gravityMps2:magnitude};
   correction='two_quiet_windows_linear_bias';
  }
 }
 const mid0=(t[0]+t[n-1])/2,mid1=endBaseline?(endBaseline.from+endBaseline.to)/2:mid0;
 const baselineAt=ts=>{const w=endBaseline?Math.max(0,Math.min(1,(ts-mid0)/(mid1-mid0))):0;return bias.map((b,j)=>b+w*((endBaseline?.xyz[j]??b)-b));};
 const dynamic=a.map((r,i)=>{const b=baselineAt(t[i]);return r.map((v,j)=>v-b[j]);});
 const v=[0,0,0],d=[0,0,0];
 return {reason:null,baseline,endBaseline,correction,validation_status:'experimental_unvalidated',rows:rows.map((r,i)=>{
   if(i){const step=(t[i]-t[i-1])/1000;for(let j=0;j<3;j++){const old=v[j];v[j]+=(dynamic[i-1][j]+dynamic[i][j])*step/2;d[j]+=(old+v[j])*step/2;}}
   return {timestamp_utc:r.timestamp_utc,original_timestamp_utc:r.original_timestamp_utc??r.timestamp_utc,timing_basis:r.timing_basis??'recorded',sample_index:r.sample_index,...Object.fromEntries(axes.flatMap((x,j)=>[[`v${x}_mm_s`,v[j]*1000],[`d${x}_mm`,d[j]*1000]])),vibration_mm_s:Math.hypot(...v)*1000};
 })};
}
export function estimateMotion(rows,prefix,meta){
 if(meta?.downsampling?.method!=='none'||meta.downsampling.stride!==1||meta.total_samples!==rows.length)return {rows:[],segments:[],reason:'Full-resolution acceleration required'};
 const timing=prepareMotionTiming(rows,prefix);
 const split=splitRecording(timing.rows,prefix);
 // Only the initial contiguous segment may establish the reference. After a gap,
 // unknown velocity cannot be reset to zero just because the samples look quiet.
 const initial=split.segments[0];
 const result=initial&&initial[0]===timing.rows[0]?integrateSegment(initial,prefix,split.segments.length===1&&initial.length===timing.rows.length):{rows:[],reason:'Initial reference unavailable'};
 const segments=result.rows.length?[result]:[];
 return {rows:result.rows,segments,timing:{omittedInitialSamples:timing.omittedInitialSamples,repairedIndices:timing.repairedIndices},nominalMs:split.nominalMs,blocked:split.segments.length-segments.length,reason:result.reason,baseline:result.baseline??null,endBaseline:result.endBaseline??null,correction:result.correction??null,validation_status:'experimental_unvalidated'};
}
export function motionSeries(records,sensor,mode,range){
 const lo=timeMs(range?.from),hi=timeMs(range?.to);const colors=['#4ba3e3','#e6a34d','#55b9a0'];
 return axes.map((axis,i)=>({name:`${mode==='displacement'?'D':mode==='velocity'?'V':'A'}${axis.toUpperCase()}`,color:colors[i],data:records.flatMap(rows=>rows.map(r=>[timeMs(r.timestamp_utc),r[mode==='displacement'?`d${axis}_mm`:mode==='velocity'?`v${axis}_mm_s`:`${sensor}_${axis}_mps2`]])).filter(([t,v])=>finite(t)&&finite(v)&&(!finite(lo)||t>=lo)&&(!finite(hi)||t<=hi)).sort((a,b)=>a[0]-b[0])})).filter(s=>s.data.length);
}
// Keep independent records as separate chart series and insert null at every segment break.
export function chartMotionSeries(recordSegments,sensor,mode,range){
 const lo=timeMs(range?.from),hi=timeMs(range?.to), colors=['#4ba3e3','#e6a34d','#55b9a0'];
 const keys=mode==='vibration'?['vibration_mm_s']:axes.map(x=>mode==='acceleration'?`${sensor}_${x}_mps2`:mode==='velocity'?`v${x}_mm_s`:`d${x}_mm`);
 return recordSegments.flatMap((segments,rec)=>keys.flatMap((key,i)=>{
  const data=[];
  for(const seg of segments){
   const points=seg.map(r=>[timeMs(r.timestamp_utc),finite(r[key])?r[key]:null]).filter(([t])=>finite(t)&&(!finite(lo)||t>=lo)&&(!finite(hi)||t<=hi));
   if(!points.length)continue;
   if(data.length)data.push([points[0][0],null]);
   data.push(...points);
  }
  if(!data.some(p=>finite(p[1])))return [];
  return [{name:mode==='vibration'?'Resultant':axes[i].toUpperCase(),color:mode==='vibration'?'#8b83cf':colors[i],data,id:`${mode}-${rec}-${i}`}];
 }));
}
export function latestRecordBounds(records,domain){
 let latest=null;
 for(const record of records){let from=Infinity,to=-Infinity;for(const row of record.rows){const t=timeMs(row.timestamp_utc);if(finite(t)&&t>=domain.from&&t<=domain.to){from=Math.min(from,t);to=Math.max(to,t);}}if(finite(from)&&(!latest||to>latest.to))latest={from,to};}
 if(!latest)return domain;
 if(latest.from===latest.to)return {from:Math.max(domain.from,latest.from-500),to:Math.min(domain.to,latest.to+500)};
 return latest;
}
// Prefer the latest available valid motion estimate; fall back to real raw acceleration.
export function preferredMotionBounds(records,estimates,domain){
 const eligible=estimates.filter(m=>m.rows.some(r=>{const t=timeMs(r.timestamp_utc);return finite(t)&&t>=domain.from&&t<=domain.to;}));
 return latestRecordBounds(eligible.length?eligible:records,domain);
}
export function vibrationSummary(segments){
 const peaks=[0,0,0];let peak=null;
 for(const seg of segments)for(const r of seg.rows){for(let i=0;i<3;i++)peaks[i]=Math.max(peaks[i],Math.abs(r[`v${axes[i]}_mm_s`]));peak=Math.max(peak??0,r.vibration_mm_s);}
 return peak===null?null:{axisPpv:peaks,peakResultant:peak};
}
export function syncWindow(range,appliedAt){
 const lo=timeMs(range?.from),hi=timeMs(range?.to);const to=finite(hi)?hi:appliedAt;
 if(!finite(to)||(finite(lo)&&lo>=to))return null;
 const from=Math.max(finite(lo)?lo:-Infinity,to-3600000);
 return {from,to,restricted:!finite(lo)||from>lo};
}

// Availability is used only to locate an observed synchronization window.
export function observedSyncWindow(payload,siteId,deviceId,range,appliedAt){
 const base=syncWindow(range,appliedAt);if(!base)return null;
 if(payload?.source!=='actual'||payload.site_id!==siteId||!Array.isArray(payload.devices))throw Error('Invalid RAWX availability response');
 const lo=timeMs(range?.from),hi=base.to;
 const last=payload.devices.filter(x=>deviceId==='BASE-01'?x.device_id?.startsWith('ROVER-')&&x.device_id!=='ROVER-01':x.device_id===deviceId)
 .map(x=>timeMs(x.last_epoch)).filter(t=>finite(t)&&t<=hi&&(!finite(lo)||t>=lo));
 if(!last.length)return null;
 const to=Math.min(hi,Math.max(...last)+1);
 const from=Math.max(finite(lo)?lo:-Infinity,to-3600000);
 return from<to?{from,to,restricted:true,observed:true}:null;
}

// Load every distinct matching recording, sequentially, under an explicit browser budget.
export async function loadEventRecordings({choices,source,authFetch,referenceWaveforms,syntheticWaveform,signal,maxRows=100000}){
 const records=[],seen=new Set();let failed=0,totalRows=0,limited=false;
 for(const event of choices){
  if(signal.aborted)break;
  const key=JSON.stringify([event.device_id,event.source_file]);
  if(seen.has(key))continue;
  seen.add(key);
  try{
   let meta;
   if(source==='actual'){
    if(!event.raw_available){failed++;continue;}
    meta=await loadFullWaveform({event,authFetch,signal,maxRows:maxRows-totalRows});
    if(!meta){limited=true;break;}
   }else{
    const rows=source==='reference'?(referenceWaveforms[event.source_file]||[]):syntheticWaveform();
    meta={rows,total_samples:rows.length,downsampling:{method:'none',stride:1}};
   }
   if(signal.aborted)break;
   if(totalRows+meta.rows.length>maxRows){limited=true;break;}
   totalRows+=meta.rows.length;records.push(meta);
  }catch{if(signal.aborted)break;failed++;}
 }
 return {records,failed,limited,loading:false};
}
// Fit available measurement timestamps, not an empty multi-day extent.
export function measurementDomain(records,events,range){
 const lo=timeMs(range?.from),hi=timeMs(range?.to);let from=Infinity,to=-Infinity;
 const include=t=>{if(!finite(t)||(finite(lo)&&t<lo)||(finite(hi)&&t>hi))return;from=Math.min(from,t);to=Math.max(to,t);};
 for(const record of records)for(const row of record.rows)include(timeMs(row.timestamp_utc));
 for(const event of events)for(const series of ppvSeries(event))for(const point of series.data)include(point[0]);
 if(!finite(from)||!finite(to))return null;
 if(from===to){from=Math.max(finite(lo)?lo:-Infinity,from-500);to=Math.min(finite(hi)?hi:Infinity,to+500);}
 return from<to?{from,to}:null;
}
