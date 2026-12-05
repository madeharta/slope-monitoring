import test from "node:test";
import assert from "node:assert/strict";
import { timeMs, eventKey, selectEvents, eventDomain, eventFocusBounds, formatWib, validateWave, displacementSeries, waveformSeries, canEstimateVelocity, ppvSeries, rawMagnitudeStats, makeEventChartOption, EVENT_CONTEXT_MS } from "../src/pages/analysisEventData.js";
const t="2026-12-04T01:00:00.000Z";
const event={event_id:1,device_id:"R1",site_id:"S1",source_file:"a.csv",event_start:t,event_end:"2026-12-04T01:00:10Z",raw_available:true};
const row={device_id:"R1",source_file:"a.csv",timestamp_utc:t,adxl355_x_mps2:0,adxl355_y_mps2:3,adxl355_z_mps2:4};
const meta={source:"actual",device_id:"R1",source_file:"a.csv",rows:[row],total_samples:1,returned_samples:1,downsampling:{method:"none",stride:1}};
const scope={source:"actual",siteId:"S1",deviceId:"R1"};
test("timezone is explicit, WIB equals UTC, fractional milliseconds retained",()=>{
  assert.equal(timeMs(t),timeMs("2026-12-04T08:00:00+07:00"));
  assert.ok(Number.isNaN(timeMs("2026-12-04T01:00:00")));
  assert.ok(Math.abs(timeMs("2026-12-04T01:00:00.000123Z")-timeMs(t)-.123)<.001);
});
test("event identity includes device, event and source file; same file does not collide across devices",()=>{
  assert.notEqual(eventKey(event),eventKey({...event,device_id:"R2"}));
  assert.notEqual(eventKey(event),eventKey({...event,event_id:2}));
});
test("latest event selected first; catalog deduplicated and scope/time bounded",()=>{
  const later={...event,event_id:2,event_start:"2026-12-04T01:00:11Z",event_end:"2026-12-04T01:00:12Z",raw_available:false};
  const range={from:"2026-12-04T00:59:00Z",to:"2026-12-04T01:01:00Z"};
  assert.deepEqual(selectEvents([event,event,{...event,event_id:3,site_id:"S2"},{...event,event_id:4,device_id:"R2"},later],scope,range),[later,event]);
  assert.equal(selectEvents([event],scope,{from:"2026-12-04T01:01:00Z",to:"2026-12-04T01:02:00Z"}).length,0);
});
test("actual invalid time never inferred from received time; reference may use waveform bounds",()=>{
  const bad={...event,event_start:null,event_end:null,source_received_at:t};
  assert.equal(eventDomain(bad,[row],"actual"),null);
  assert.equal(eventDomain(bad,[row],"reference").start,timeMs(t));
  assert.equal(eventDomain({...event,event_end:"2026-12-06T00:00:00Z"}),null);
});
test("domain includes returned raw bounds and bounded context, not manufactured samples",()=>{
  const before={...row,timestamp_utc:"2026-12-04T00:59:55Z"};
  const d=eventDomain(event,[before]);
  assert.equal(d.start,timeMs(before.timestamp_utc));
  assert.equal(d.from,d.start-EVENT_CONTEXT_MS);
  assert.equal(d.to,d.end+EVENT_CONTEXT_MS);
});
test("waveform validates exact source/device/row provenance and transport",()=>{
  assert.equal(validateWave(meta,event),meta);
  for(const bad of [{...meta,device_id:"R2"},{...meta,source:"synthetic"},{...meta,source_file:"b.csv"},{...meta,rows:[{...row,device_id:"R2"}]},{...meta,rows:[{...row,timestamp_utc:null}]},{...meta,total_samples:0},{...meta,returned_samples:2}]) assert.throws(()=>validateWave(bad,event));
});
test("displacement uses same device and mm only; no aggregate, direct GNSS or null conversion",()=>{
  const d=eventDomain(event); const p={device_id:"R1",quantity:"displacement",unit:"mm",points:[[t,0],[t,null],[t,"3"],["2026-12-03T01:00:00Z",9]]};
  const body={series:[{quantity:"displacement",points:[[t,99]]}],device_series:[p,{...p,device_id:"R2",points:[[t,88]]},{...p,unit:"m",points:[[t,1]]},{...p,quantity:"latitude",points:[[t,9]]}]};
  assert.deepEqual(displacementSeries(body,"R1",d)[0].data,[[timeMs(t),0]]);
  assert.deepEqual(displacementSeries(body,"R3",d),[]);
  assert.throws(()=>displacementSeries({series:body.series},"R1",d));
});
test("waveform and magnitude preserve zero, exclude null, never interpolate",()=>{
  const rows=[row,{...row,adxl355_x_mps2:null,adxl355_y_mps2:null,adxl355_z_mps2:null}];
  assert.deepEqual(waveformSeries(rows,"adxl355")[0].data,[[timeMs(t),0]]);
  assert.deepEqual(rawMagnitudeStats(rows,"adxl355"),{peak:5,rms:5});
  assert.deepEqual(rawMagnitudeStats([rows[1]],"adxl355"),{peak:null,rms:null});
});
test("integration blocked for downsampling, missing data, short or unverified transport",()=>{
  const rows=Array.from({length:20},()=>({...row}));
  const m={total_samples:20,downsampling:{method:"none",stride:1}};
  assert.equal(canEstimateVelocity(rows,"adxl355",m),true);
  assert.equal(canEstimateVelocity(rows,"adxl355",{...m,downsampling:{method:"deterministic_stride",stride:2}}),false);
  assert.equal(canEstimateVelocity(rows,"adxl355",{...m,total_samples:21}),false);
  assert.equal(canEstimateVelocity(rows.slice(0,19),"adxl355",m),false);
  assert.equal(canEstimateVelocity([{...row,adxl355_x_mps2:null},...rows.slice(1)],"adxl355",m),false);
  assert.equal(canEstimateVelocity(rows,"adxl355",null),false);
});
test("PPV uses event start with actual server metric, preserves zero",()=>{
  assert.deepEqual(ppvSeries({...event,adxl355_ppv_mm_s:0,mpu9250_ppv_mm_s:null})[0].data,[[timeMs(t),0]]);
  assert.deepEqual(ppvSeries({...event,event_start:null,adxl355_ppv_mm_s:2}),[]);
});
test("two grids share exactly same time bounds, linked cursor/zoom, no snap or interpolation",()=>{
  const domain=eventDomain(event);const s={name:"3D",data:[[timeMs(t),0]],color:"#fff"};
  const option=makeEventChartOption({domain,displacement:[s],lower:[{...s,name:"X"}],lowerUnit:"m/s²",lowerTitle:"Raw",textColor:"#fff",gridColor:"#333"});
  assert.equal(option.grid.length,2);
  assert.deepEqual(option.xAxis.map(x=>[x.min,x.max]),[[domain.from,domain.to],[domain.from,domain.to]]);
  assert.deepEqual(option.axisPointer.link[0].xAxisIndex,[0,1]);
  assert.ok(option.xAxis.every(x=>x.axisPointer.snap===false));
  assert.ok(option.dataZoom.every(x=>JSON.stringify(x.xAxisIndex)==="[0,1]"));
  assert.deepEqual(option.series.map(x=>[x.type,x.xAxisIndex,x.yAxisIndex]),[["scatter",0,0],["scatter",1,1]]);
});

test("focus bounds retain the exact recording window; single epoch gets display padding only",()=>{
  const d=eventDomain(event); assert.deepEqual(eventFocusBounds(d),[d.start,d.end]);
  const one={...d,end:d.start}; assert.deepEqual(eventFocusBounds(one),[one.start-1000,one.start+1000]);
  assert.match(formatWib(timeMs("2026-12-04T01:00:00.123456Z"),true),/08:00:00\.123456 WIB$/);
});
