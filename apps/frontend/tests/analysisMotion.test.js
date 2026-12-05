import test from 'node:test';import assert from 'node:assert/strict';import {estimateMotion,motionSeries,syncWindow} from '../src/pages/analysisMotion.js';
const start=Date.parse('2026-12-05T00:00:00Z');
const rows=Array.from({length:401},(_,i)=>({timestamp_utc:new Date(start+i*10).toISOString(),sample_index:i,adxl355_x_mps2:i>=21?1:0,adxl355_y_mps2:0,adxl355_z_mps2:9.80665}));
const meta={total_samples:rows.length,downsampling:{method:'none',stride:1}};
test('quiet baseline and trapezoidal double integration',()=>{const r=estimateMotion(rows,'adxl355',meta);assert.equal(r.reason,null);assert.ok(Math.abs(r.rows[20].dx_mm)<1e-8);assert.ok(Math.abs(r.rows[120].vx_mm_s-995)<1e-8);assert.ok(Math.abs(r.rows[120].dx_mm-495.025)<1e-6);});
test('reject downsampling and noisy initial baseline; retain only valid pre-gap portion',()=>{
 assert.equal(estimateMotion(rows,'adxl355',{...meta,downsampling:{method:'stride',stride:2}}).rows.length,0);
 assert.equal(estimateMotion(rows.map((r,i)=>i===3?{...r,adxl355_x_mps2:10}:r),'adxl355',meta).rows.length,0);
 for(const bad of [{sample_index:900},{adxl355_x_mps2:null},{timestamp_utc:rows[99].timestamp_utc}]){
  const result=estimateMotion(rows.map((r,i)=>i===100?{...r,...bad}:r),'adxl355',meta);
  assert.equal(result.rows.length,100);assert.equal(result.rows.at(-1).sample_index,99);assert.equal(result.segments.length,1);
 }
});
test('range clipping and zero preservation',()=>{const x=estimateMotion(rows,'adxl355',meta);const s=motionSeries([x.rows],'adxl355','displacement',{from:rows[1].timestamp_utc,to:rows[2].timestamp_utc});assert.equal(s[0].data.length,2);assert.equal(s[0].data[0][1],0);});
test('sync window is bounded and anchored at applied end',()=>{assert.deepEqual(syncWindow({from:'2026-12-01T00:00:00Z',to:'2026-12-05T00:00:00Z'},0),{from:start-3600000,to:start,restricted:true});assert.equal(syncWindow({from:'2026-12-06T00:00:00Z',to:'2026-12-05T00:00:00Z'},0),null);});
import {observedSyncWindow} from '../src/pages/analysisMotion.js';
test('select latest observed hour for inactive rover, never another rover',()=>{const range={from:'2026-12-01T00:00:00Z',to:'2026-12-05T00:00:00Z'};const payload={source:'actual',site_id:'S',devices:[{device_id:'ROVER-B1-01',last_epoch:'2026-12-02T10:00:00Z'},{device_id:'ROVER-B1-02',last_epoch:'2026-12-05T00:00:00Z'}]};const w=observedSyncWindow(payload,'S','ROVER-B1-01',range,start);assert.equal(w.to,Date.parse('2026-12-02T10:00:00Z')+1);assert.equal(w.to-w.from,3600000);assert.equal(observedSyncWindow(payload,'S','ROVER-B1-03',range,start),null);assert.throws(()=>observedSyncWindow(payload,'other','ROVER-B1-01',range,start));});
test('multiple independent recordings are not integrated together',()=>{const a=estimateMotion(rows,'adxl355',meta).rows;const b=estimateMotion(rows.map(r=>({...r,timestamp_utc:new Date(Date.parse(r.timestamp_utc)+3600000).toISOString()})),'adxl355',meta).rows;assert.equal(b[0].dx_mm,0);const s=motionSeries([a,b],'adxl355','displacement',null);assert.equal(s[0].data.length,802);assert.ok(s[0].data[401][0]-s[0].data[400][0]>3500000);});
import {loadEventRecordings,measurementDomain} from '../src/pages/analysisMotion.js';
test('automatic loading deduplicates source files and preserves device provenance',async()=>{const calls=[];const e={device_id:'R1',source_file:'one.csv',raw_available:true};const authFetch=async(url)=>{calls.push(url);const q=new URL(url,'https://test.invalid').searchParams;const file=q.get('file_name');const row={...rows[0],device_id:'R1',source_file:file};return {ok:true,json:async()=>({source:'actual',device_id:'R1',source_file:file,rows:[row],total_samples:1,returned_samples:1,pagination:{has_more:false,next_cursor:null},downsampling:{method:'none',stride:1}})};};const result=await loadEventRecordings({choices:[e,e,{...e,source_file:'two.csv'},{...e,source_file:'missing.csv',raw_available:false}],source:'actual',authFetch,signal:new AbortController().signal});assert.equal(calls.length,2);assert.equal(result.records.length,2);assert.equal(result.failed,1);assert.match(calls[0],/max_points=5000/);});
test('automatic loader reports cap and abort, never returns mixed device',async()=>{const e={device_id:'R1',source_file:'x',raw_available:true};const authFetch=async()=>({ok:true,json:async()=>({source:'actual',device_id:'R2',source_file:'x',rows:[]})});const c=new AbortController();let result=await loadEventRecordings({choices:[e],source:'actual',authFetch,signal:c.signal});assert.equal(result.failed,1);assert.equal(result.records.length,0);result=await loadEventRecordings({choices:[e],source:'reference',referenceWaveforms:{x:rows},signal:c.signal,maxRows:10});assert.equal(result.limited,true);c.abort();result=await loadEventRecordings({choices:[e],source:'actual',authFetch:()=>assert.fail('aborted request'),signal:c.signal});assert.equal(result.records.length,0);});
test('chart domain fits observed samples, not entire multi-day filter',()=>{const range={from:'2026-12-01T00:00:00Z',to:'2026-12-06T00:00:00Z'};assert.deepEqual(measurementDomain([{rows}],[],range),{from:start,to:start+4000});assert.equal(measurementDomain([],[],range),null);});

import {splitRecording,chartMotionSeries,latestRecordBounds,vibrationSummary} from '../src/pages/analysisMotion.js';
import {makeMotionChartOption} from '../src/pages/analysisEventData.js';
test('actual measured XYZ reference, relative velocity, displacement and resultant use the same samples',()=>{
 const b=[0.2,-0.3,9.79];const a=rows.map((r,i)=>({...r,adxl355_x_mps2:b[0]+(i>=21?1:0),adxl355_y_mps2:b[1]+(i>=21?2:0),adxl355_z_mps2:b[2]}));
 const m=estimateMotion(a,'adxl355',meta);assert.equal(m.segments.length,1);assert.equal(m.baseline.samples,20);
 for(let j=0;j<3;j++)assert.ok(Math.abs(m.baseline.xyz[j]-b[j])<1e-10);
 const r=m.rows[120];assert.ok(Math.abs(r.vx_mm_s-995)<1e-6);assert.ok(Math.abs(r.vy_mm_s-1990)<1e-6);assert.ok(Math.abs(r.dx_mm-495.025)<1e-6);assert.ok(Math.abs(r.vibration_mm_s-Math.hypot(r.vx_mm_s,r.vy_mm_s,r.vz_mm_s))<1e-6);
 const peak=vibrationSummary(m.segments);assert.ok(peak.peakResultant>=Math.max(...peak.axisPpv));
});
test('timestamp gaps and index resets are not integrated; no fresh zero baseline after a gap',()=>{
 const g=rows.map((r,i)=>i>=80?{...r,sample_index:r.sample_index+1}:r);
 const s=splitRecording(g);assert.equal(s.segments.length,2);assert.equal(s.nominalMs,10);
 const m=estimateMotion(g,'adxl355',meta);assert.equal(m.rows.length,80);assert.equal(m.blocked,1);
 const charts=chartMotionSeries([s.segments],'adxl355','acceleration',null);assert.equal(charts[0].data.filter(p=>p[1]===null).length,1);
});
test('raw samples with absent index still render as isolated points; no derived estimate',()=>{
 const a=rows.map(r=>({...r,sample_index:null}));const s=splitRecording(a);
 assert.equal(s.segments.length,a.length);assert.equal(estimateMotion(a,'adxl355',meta).rows.length,0);
 assert.equal(chartMotionSeries([s.segments],'adxl355','acceleration',null)[0].data.filter(p=>p[1]!==null).length,a.length);
});
test('four charts share actual time bounds, initial latest zoom and null breaks',()=>{
 const records=[{rows},{rows:rows.map(r=>({...r,timestamp_utc:new Date(Date.parse(r.timestamp_utc)+86400000).toISOString()}))}];
 const domain=measurementDomain(records,[],null),focus=latestRecordBounds(records,domain);assert.equal(focus.from,start+86400000);assert.equal(focus.to,focus.from+4000);
 const panels=['acceleration','velocity','displacement','vibration'].map(title=>({title,unit:'test',series:[{name:'X',id:title,color:'#fff',data:[[start,0],[start+10,null],[start+20,1]]}]}));
 const opt=makeMotionChartOption({domain,focus,panels,textColor:'#fff',gridColor:'#eee'});assert.equal(opt.grid.length,4);assert.deepEqual(opt.axisPointer.link[0].xAxisIndex,[0,1,2,3]);assert.deepEqual(opt.dataZoom[0].xAxisIndex,[0,1,2,3]);assert.equal(opt.dataZoom[0].startValue,focus.from);assert.ok(opt.series.every(s=>s.connectNulls===false&&s.type==='line'));
});

import {preferredMotionBounds} from '../src/pages/analysisMotion.js';
test('auto focus prefers eligible motion rather than silently hiding it behind a later rejected recording',()=>{
 const m=estimateMotion(rows,'adxl355',meta),later={rows:rows.map(r=>({...r,timestamp_utc:new Date(Date.parse(r.timestamp_utc)+86400000).toISOString()}))};const records=[{rows},later],domain=measurementDomain(records,[],null);
 assert.deepEqual(preferredMotionBounds(records,[m,{rows:[]}],domain),{from:start,to:start+4000});
 assert.deepEqual(preferredMotionBounds(records,[{rows:[]},{rows:[]}],domain),{from:start+86400000,to:start+86404000});
});

import {prepareMotionTiming} from '../src/pages/analysisMotion.js';
const jitterRows=Array.from({length:800},(_,i)=>({...rows[0],sample_index:i,timestamp_utc:new Date(start+(i===0?0:i===500?500:i-1)).toISOString(),adxl355_x_mps2:i>250?0.1:0}));
const jitterMeta={total_samples:jitterRows.length,downsampling:{method:'none',stride:1}};
test('observed initial duplicate and bracketed 2/0 ms timing repair preserve source rows',()=>{
 const original=JSON.stringify(jitterRows);const t=prepareMotionTiming(jitterRows,'adxl355');assert.equal(t.omittedInitialSamples,1);assert.deepEqual(t.repairedIndices,[500]);assert.equal(Date.parse(t.rows[499].timestamp_utc),start+499);assert.equal(t.rows[499].original_timestamp_utc,jitterRows[500].timestamp_utc);assert.equal(JSON.stringify(jitterRows),original);
 const m=estimateMotion(jitterRows,'adxl355',jitterMeta);assert.equal(m.rows.length,799);assert.equal(m.baseline.samples,200);assert.equal(m.rows.at(-1).sample_index,799);assert.equal(m.rows[499].timing_basis,'inferred_bracketed_1ms');assert.equal(m.validation_status,'experimental_unvalidated');
});
test('real gaps and uncorroborated timing anomalies remain hard stops',()=>{
 const gap=jitterRows.map((r,i)=>i>=650?{...r,timestamp_utc:new Date(Date.parse(r.timestamp_utc)+288).toISOString()}:r);const m=estimateMotion(gap,'adxl355',jitterMeta);assert.equal(m.rows.length,649);assert.equal(m.rows.at(-1).sample_index,649);assert.equal(m.blocked,1);
 const bad=jitterRows.map((r,i)=>i===502?{...r,sample_index:900}:r);assert.deepEqual(prepareMotionTiming(bad,'adxl355').repairedIndices,[]);assert.equal(estimateMotion(bad,'adxl355',jitterMeta).rows.at(-1).sample_index,499);
});
test('never skip a non-duplicate initial sample or arbitrary missing samples to find baseline',()=>{
 const gap=jitterRows.map((r,i)=>i===0?{...r,timestamp_utc:new Date(start-289).toISOString()}:r);assert.equal(prepareMotionTiming(gap,'adxl355').omittedInitialSamples,0);assert.equal(estimateMotion(gap,'adxl355',jitterMeta).rows.length,0);
 const bad=jitterRows.map((r,i)=>i===1?{...r,sample_index:900}:r);assert.equal(estimateMotion(bad,'adxl355',jitterMeta).rows.length,0);
});

test('two measured quiet windows remove linear bias without forcing endpoint rest',()=>{
 const x=Array.from({length:4001},(_,i)=>({...rows[0],sample_index:i,timestamp_utc:new Date(start+i).toISOString(),adxl355_x_mps2:0.002*i/4000+(i>=1000&&i<2000?0.1:0)}));
 const m=estimateMotion(x,'adxl355',{...meta,total_samples:x.length});assert.equal(m.correction,'two_quiet_windows_linear_bias');assert.ok(m.endBaseline);assert.ok(m.rows.at(-1).vx_mm_s>90);assert.ok(m.rows.at(-1).dx_mm>100);
});
test('quiet tail is not used across gap or when baseline vector changes substantially',()=>{
 const x=Array.from({length:1001},(_,i)=>({...rows[0],sample_index:i,timestamp_utc:new Date(start+i).toISOString(),adxl355_x_mps2:i>700?0.2:0}));
 assert.equal(estimateMotion(x,'adxl355',{...meta,total_samples:x.length}).correction,'initial_baseline_only');
 const g=x.map((r,i)=>i>=600?{...r,timestamp_utc:new Date(start+i+300).toISOString()}:r);const m=estimateMotion(g,'adxl355',{...meta,total_samples:x.length});assert.equal(m.correction,'initial_baseline_only');assert.equal(m.rows.length,600);
});

test('motion chart uses two columns with responsive stacked fallback and shared zoom',()=>{
 const domain={from:start,to:start+1000},focus=domain,panels=Array.from({length:4},()=>({title:'Motion',unit:'mm',series:[]}));
 const opt=makeMotionChartOption({domain,focus,panels});
 assert.equal(opt.grid[0].top,opt.grid[1].top);assert.equal(opt.grid[2].top,opt.grid[3].top);assert.notEqual(opt.grid[0].left,opt.grid[1].left);assert.ok(opt.grid[2].top>opt.grid[0].top);assert.deepEqual(opt.dataZoom[1].xAxisIndex,[0,1,2,3]);
 const narrow=makeMotionChartOption({domain,focus,panels,columns:1});assert.ok(narrow.grid.every((g,i)=>i===0||g.top>narrow.grid[i-1].top));
});

import {buildMotionHoverIndex,motionHoverAt} from '../src/pages/analysisEventData.js';
const hoverSeries=(name,data,baseline=false)=>({name,data,baseline});
const hoverPanels=[
 {title:'Raw',unit:'m/s²',series:[hoverSeries('X',[[1000,1],[1001,2],[1010,null],[1010,3],[1011,4]]),hoverSeries('Y',[[1000,5],[1001,6]]),hoverSeries('Baseline X',[[1000,9],[1011,9]],true)]},
 {title:'Velocity',unit:'mm/s',series:[hoverSeries('X',[[1000,0],[1001,7]])]},
 {title:'Displacement',unit:'mm',series:[hoverSeries('X',[[1000,0],[1001,8]])]},
 {title:'Vibration',unit:'mm/s',series:[hoverSeries('Resultant',[[1000,0],[1001,9]])]},
];
test('hover selects one actual timestamp and exact values in all four panels',()=>{
 const h=motionHoverAt(buildMotionHoverIndex(hoverPanels),1000.8);
 assert.equal(h.timestamp,1001);assert.deepEqual(h.panels.map(p=>p[0].value),[2,7,8,9]);assert.equal(h.panels[0][1].value,6);assert.equal(h.panels[0][2].value,null);
 assert.equal(motionHoverAt(buildMotionHoverIndex(hoverPanels),1000).panels[1][0].value,0);
});
test('hover never borrows motion from nearby timestamps or across explicit gaps',()=>{
 const index=buildMotionHoverIndex(hoverPanels);
 assert.equal(motionHoverAt(index,1005),null);assert.equal(motionHoverAt(index,999),null);assert.equal(motionHoverAt(index,1012),null);
 const h=motionHoverAt(index,1010.1);assert.equal(h.timestamp,1010);assert.deepEqual(h.panels.map(p=>p[0].value),[3,null,null,null]);
});
test('conflicting duplicate timestamps are unavailable instead of averaged',()=>{
 const panels=hoverPanels.map((p,i)=>i? p:{...p,series:[hoverSeries('X',[[1000,1],[1000,2],[1001,3]])]});
 const h=motionHoverAt(buildMotionHoverIndex(panels),1000);assert.equal(h.panels[0][0].value,null);assert.equal(h.panels[1][0].value,0);
});
test('zoom slider spans chart width and links all four axes',()=>{
 const domain={from:1000,to:1011};const opt=makeMotionChartOption({domain,focus:domain,panels:hoverPanels});
 assert.equal(opt.dataZoom[1].left,12);assert.equal(opt.dataZoom[1].right,12);assert.deepEqual(opt.dataZoom[1].xAxisIndex,[0,1,2,3]);assert.deepEqual(opt.axisPointer.link[0].xAxisIndex,[0,1,2,3]);assert.equal(opt.tooltip.showContent,false);
});
