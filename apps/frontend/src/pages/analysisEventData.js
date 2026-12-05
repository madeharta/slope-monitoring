// Event Explorer uses actual measurement timestamps, never position-to-displacement conversion.
export const EVENT_CONTEXT_MS = 5 * 60 * 1000;
export const EVENT_CATALOG_LIMIT = 200;
const MAX_EVENT_SPAN_MS = 24 * 60 * 60 * 1000;
export const WAVE_MAX_POINTS = 5000;
const AXES = ["x", "y", "z"];
const COLORS = ["#4ba3e3", "#e6a34d", "#55b9a0", "#b18ae2", "#dd7777", "#9ca3af"];
export function timeMs(value) {
  // Require explicit timezone. Preserve millisecond-level sub-ms fractions for plotting.
  if (typeof value !== "string" || !/(Z|[+-]\d\d:?\d\d)$/i.test(value)) return NaN;
  const t = Date.parse(value);
  if (!Number.isFinite(t)) return NaN;
  const f = /\.(\d+)(?:Z|[+-]\d\d:?\d\d)$/i.exec(value);
  return t + (f ? Number(`0.${f[1].slice(3) || "0"}`) : 0);
}
export const finite = (value) => typeof value === "number" && Number.isFinite(value);
export const eventKey = (event) => JSON.stringify([event.device_id, event.event_id, event.source_file]);
export function selectEvents(events, scope, range) {
  const from = timeMs(range?.from), to = timeMs(range?.to);
  const bounded = Number.isFinite(from) && Number.isFinite(to) && from < to;
  const unique = new Map();
  for (const e of Array.isArray(events) ? events : []) {
    if (!e || !e.source_file || !e.device_id || e.device_id !== scope.deviceId) continue;
    if (scope.source === "actual") {
      if (e.site_id !== scope.siteId) continue;
      const a = timeMs(e.event_start), b = timeMs(e.event_end);
      if (bounded && (!Number.isFinite(a) || !Number.isFinite(b) || b < a || b < from || a > to)) continue;
    }
    if (!unique.has(eventKey(e))) unique.set(eventKey(e), e);
  }
  return [...unique.values()].sort((a, b) => (timeMs(b.event_start) || 0) - (timeMs(a.event_start) || 0));
}
export function eventDomain(event, rows = [], source = "actual") {
  let start = timeMs(event?.event_start), end = timeMs(event?.event_end);
  const times = rows.map(r => timeMs(r.timestamp_utc)).filter(Number.isFinite);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end < start) {
    if (source === "actual" || !times.length) return null;
    start = Math.min(...times); end = Math.max(...times);
  }
  // Include actual returned waveform bounds if present; not a claim about pre/post-trigger coverage.
  if (times.length) { start = Math.min(start, ...times); end = Math.max(end, ...times); }
  if (end - start > MAX_EVENT_SPAN_MS) return null;
  const from = Math.floor(start) - EVENT_CONTEXT_MS, to = Math.ceil(end) + EVENT_CONTEXT_MS;
  return { start, end, from, to };
}
export function validateWave(payload, event) {
  if (payload?.source !== "actual" || payload.device_id !== event.device_id || payload.source_file !== event.source_file || !Array.isArray(payload.rows)) {
    throw new Error("Waveform response does not match the selected event/device.");
  }
  if (payload.rows.length > WAVE_MAX_POINTS || payload.rows.some(r => !r || r.device_id !== event.device_id || r.source_file !== event.source_file || !Number.isFinite(timeMs(r.timestamp_utc)))) {
    throw new Error("Invalid waveform rows or mixed-device data.");
  }
  if (!Number.isInteger(payload.total_samples) || payload.total_samples < payload.rows.length || payload.returned_samples !== payload.rows.length || !payload.downsampling || !Number.isInteger(payload.downsampling.stride) || payload.downsampling.stride < 1) {
    throw new Error("Invalid waveform transport metadata.");
  }
  return payload;
}
export function displacementSeries(payload, deviceId, domain) {
  if (!Array.isArray(payload?.device_series)) throw new Error("Device-specific displacement data unavailable.");
  const labels = { displacement: "3D resultant", disp_e: "East", disp_n: "North", disp_u: "Vertical" };
  return Object.keys(labels).map((q, i) => {
    const data = payload.device_series.filter(s => s.device_id === deviceId && s.quantity === q && s.unit === "mm")
      .flatMap(s => Array.isArray(s.points) ? s.points : [])
      .filter(p => Array.isArray(p) && finite(p[1]) && Number.isFinite(timeMs(p[0])) && timeMs(p[0]) >= domain.from && timeMs(p[0]) <= domain.to)
      .map(p => [timeMs(p[0]), p[1]]).sort((a,b) => a[0]-b[0]);
    return { name: labels[q], data, color: COLORS[i] };
  }).filter(s => s.data.length);
}
export function waveformSeries(rows, prefix, velocity = false) {
  return AXES.map((axis, i) => ({ name: `${axis.toUpperCase()}`, color: COLORS[i], data: rows
    .map(r => [timeMs(r.timestamp_utc), r[velocity ? `v${axis}_mm_s` : `${prefix}_${axis}_mps2`]])
    .filter(p => Number.isFinite(p[0]) && finite(p[1])) })).filter(s => s.data.length);
}
export function rawMagnitudeStats(rows, prefix) {
  const magnitudes = rows.filter(r => AXES.every(a => finite(r[`${prefix}_${a}_mps2`])))
    .map(r => Math.hypot(...AXES.map(a => r[`${prefix}_${a}_mps2`])));
  if (!magnitudes.length) return { peak: null, rms: null };
  return { peak: Math.max(...magnitudes), rms: Math.sqrt(magnitudes.reduce((sum,v)=>sum+v*v,0)/magnitudes.length) };
}
export function canEstimateVelocity(rows, prefix, meta) {
  return meta?.downsampling?.method === "none" && meta.downsampling.stride === 1 && meta.total_samples === rows.length &&
    rows.length >= 20 && rows.every(r => AXES.every(a => finite(r[`${prefix}_${a}_mps2`])));
}
export function ppvSeries(event) {
  const t = timeMs(event.event_start);
  return [ ["ADXL355", event.adxl355_ppv_mm_s], ["MPU9250", event.mpu9250_ppv_mm_s] ]
    .filter(([, value]) => Number.isFinite(t) && finite(value) && value >= 0)
    .map(([name,value],i) => ({ name, color: COLORS[i], data: [[t,value]] }));
}
const wib = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Jakarta", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
export function formatWib(t, precise = false) {
  if (!Number.isFinite(t)) return "—";
  const seconds = wib.format(new Date(Math.floor(t)));
  const fraction = Math.min(999999, Math.round((t - Math.floor(t/1000)*1000)*1000));
  return `${seconds}${precise ? `.${String(fraction).padStart(6,"0")}` : ""} WIB`;
}
export function eventFocusBounds(domain) {
  const start = Math.floor(domain.start), end = Math.ceil(domain.end);
  if (start < end) return [start, end];
  return [Math.max(domain.from,start-1000), Math.min(domain.to,end+1000)];
}
export function makeEventChartOption({domain, displacement, lower, lowerUnit, lowerTitle, textColor, gridColor}) {
  const axis = (index) => ({ type: "time", gridIndex: index, min: domain.from, max: domain.to, boundaryGap: false,
    axisLabel: { show: index === 1, color: textColor, hideOverlap: true, formatter: t => formatWib(t).replace(" WIB", "") },
    axisLine: { lineStyle: { color: gridColor } }, splitLine: { show: true, lineStyle: { color: gridColor } },
    axisPointer: { show: true, type: "line", snap: false, triggerTooltip: false, label: { show: index === 1, formatter: p => formatWib(Number(p.value), true) } } });
  const y = (index, name) => ({ type: "value", gridIndex: index, name: "", nameTextStyle: { color: textColor }, axisLabel: { color: textColor }, splitLine: { lineStyle: { color: gridColor } } });
  const series = (items,index) => items.map(s => ({ name: s.name, type: "scatter", xAxisIndex: index, yAxisIndex: index,
    data: s.data, symbolSize: index === 0 ? 5 : 3, itemStyle: { color: s.color }, animation: false }));
  return { animation: false, backgroundColor: "transparent", textStyle: { color: textColor },
    title: [{ text: "Estimated dynamic displacement (mm)", left: 12, top: 6, textStyle: { fontSize: 13, color: textColor } },
      { text: lowerTitle, left: 12, top: 278, textStyle: { fontSize: 13, color: textColor } }],
    legend: [{ data: displacement.map(s => s.name), top: 30, left: 68, textStyle: { color: textColor } }, { data: lower.map(s => s.name), top: 302, left: 68, textStyle: { color: textColor } }],
    grid: [{ left: 68, right: 22, top: 64, height: 190 }, { left: 68, right: 22, top: 336, height: 190 }],
    xAxis: [axis(0), axis(1)], yAxis: [y(0,"mm"),y(1,lowerUnit)],
    axisPointer: { link: [{ xAxisIndex: [0,1] }], triggerOn: "mousemove|click", lineStyle: { color: textColor, type: "solid", width: 1 } },
    dataZoom: [{ type: "inside", xAxisIndex: [0,1], filterMode: "none", start: 0, end: 100 }, { type: "slider", xAxisIndex: [0,1], filterMode: "none", bottom: 7, height: 22, showDetail: false }],
    // Item tooltip reports a real sample's own timestamp, not an interpolated/cursor value.
    tooltip: { trigger: "item", confine: true, formatter: p => `${p.seriesName}<br/>${formatWib(p.value[0], true)}<br/>${Number(p.value[1]).toFixed(4)} ${p.seriesIndex < displacement.length ? "mm" : lowerUnit}` },
    graphic: [
      ...(!displacement.length ? [{type:"text",left:"center",top:150,silent:true,style:{text:"Dynamic displacement unavailable",fill:textColor,fontSize:12}}] : []),
      ...(!lower.length ? [{type:"text",left:"center",top:420,silent:true,style:{text:"No vibration samples",fill:textColor,fontSize:12}}] : []),
    ],
    series: [...series(displacement,0),...series(lower,1)] };
}

// Hover is display-only: select one existing raw sample timestamp and look up
// exactly that timestamp in every panel. Never interpolate or bridge a gap.
export function buildMotionHoverIndex(panels) {
 const rawTimes=new Set(), rawRanges=[];
 const groups=panels.map((panel,pi)=>{
  const byName=new Map();
  for(const series of panel.series){
   if(series.baseline)continue;
   if(!byName.has(series.name))byName.set(series.name,new Map());
   const values=byName.get(series.name);
   let first=null,last=null;
   const flush=()=>{if(pi===0&&first!==null)rawRanges.push([first,last]);first=null;last=null;};
   for(const [t,v] of series.data){
    if(!finite(t)||!finite(v)){flush();continue;}
    if(last!==null&&t<=last)flush();
    if(first===null)first=t;last=t;
    if(pi===0)rawTimes.add(t);
    // Two differing values at the same timestamp are ambiguous, not averaged.
    if(values.has(t)&&values.get(t)!==v)values.set(t,null);
    else if(!values.has(t))values.set(t,v);
   }
   flush();
  }
  const names=pi===3?['Resultant']:['X','Y','Z'];
  return names.map(name=>({name,values:byName.get(name)||new Map()}));
 });
 rawRanges.sort((a,b)=>a[0]-b[0]);
 const ranges=[];
 for(const range of rawRanges){const last=ranges.at(-1);if(last&&range[0]<=last[1])last[1]=Math.max(last[1],range[1]);else ranges.push([...range]);}
 return {times:[...rawTimes].sort((a,b)=>a-b),ranges,groups};
}
export function motionHoverAt(index,cursor) {
 if(!finite(cursor)||!index.times.length)return null;
 const lower=(arr,value,key=x=>x)=>{let lo=0,hi=arr.length;while(lo<hi){const m=(lo+hi)>>1;if(key(arr[m])<value)lo=m+1;else hi=m;}return lo;};
 const r=lower(index.ranges,cursor,x=>x[0]);
 const range=index.ranges[r]?.[0]===cursor?index.ranges[r]:index.ranges[r-1];
 if(!range||cursor<range[0]||cursor>range[1])return null;
 const i=lower(index.times,cursor), candidates=[index.times[i-1],index.times[i]].filter(t=>finite(t)&&t>=range[0]&&t<=range[1]);
 if(!candidates.length)return null;
 const timestamp=candidates.reduce((a,b)=>Math.abs(a-cursor)<=Math.abs(b-cursor)?a:b);
 return {timestamp,panels:index.groups.map(group=>group.map(({name,values})=>({name,value:values.get(timestamp)??null})))};
}

// Four time-aligned panels. Null values explicitly break lines at gaps.
export function makeMotionChartOption({domain,focus,panels,textColor,gridColor,columns=2}) {
 const indices=[0,1,2,3], step=255;
 const cols=columns===1?1:2;
 const row=i=>Math.floor(i/cols), col=i=>i%cols;
 const left=i=>cols===1?76:col(i)===0?64:"56%";
 const right=i=>cols===1?24:col(i)===0?"52%":24;
 const titleLeft=i=>col(i)===0?12:"51%";
 const xAxis=indices.map(i=>({type:'time',gridIndex:i,min:domain.from,max:domain.to,boundaryGap:false,
  axisLabel:{show:true,color:textColor,hideOverlap:true,formatter:t=>formatWib(t).replace(' WIB','')},
  axisLine:{lineStyle:{color:gridColor}},splitLine:{show:true,lineStyle:{color:gridColor}},
  axisPointer:{show:true,type:'line',snap:false,triggerTooltip:false,label:{show:false,formatter:p=>formatWib(Number(p.value),true)}}}));
 const series=panels.flatMap((p,i)=>p.series.map(s=>({id:s.id,name:s.name,type:'line',xAxisIndex:i,yAxisIndex:i,data:s.data,connectNulls:false,showSymbol:true,symbolSize:2,lineStyle:{color:s.color,width:1,type:s.baseline?'dashed':'solid'},itemStyle:{color:s.color},animation:false,emphasis:{disabled:true},tooltip:{formatter:v=>finite(v.value?.[1])?`${s.name}<br/>${formatWib(v.value[0],true)}<br/>${v.value[1].toFixed(4)} ${p.unit}`:''}})));
 return {animation:false,backgroundColor:'transparent',textStyle:{color:textColor},
  title:panels.map((p,i)=>({text:`${p.title} (${p.unit})`,left:titleLeft(i),top:row(i)*step+6,textStyle:{fontSize:12,color:textColor}})),
  legend:panels.map((p,i)=>({data:[...new Set(p.series.map(s=>s.name))],left:left(i),right:right(i),top:row(i)*step+30,type:"scroll",textStyle:{color:textColor,fontSize:11},selectedMode:false})),
  grid:indices.map(i=>({left:left(i),right:right(i),top:row(i)*step+63,height:140})),xAxis,
  yAxis:indices.map(i=>({type:'value',gridIndex:i,scale:true,axisLabel:{color:textColor},splitLine:{lineStyle:{color:gridColor}}})),
  axisPointer:{link:[{xAxisIndex:indices}],triggerOn:'mousemove|click',lineStyle:{color:textColor,width:1}},
  dataZoom:[{type:'inside',xAxisIndex:indices,filterMode:'none',rangeMode:['value','value'],startValue:focus.from,endValue:focus.to},{type:'slider',xAxisIndex:indices,filterMode:'none',rangeMode:['value','value'],startValue:focus.from,endValue:focus.to,left:12,right:12,bottom:8,height:22,showDetail:false}],
  tooltip:{trigger:'item',showContent:false,confine:true},
  graphic:panels.flatMap((p,i)=>p.series.some(s=>s.data.some(v=>finite(v[1])))?[]:[{type:'text',left:cols===1?"center":col(i)===0?"22%":"72%",top:row(i)*step+130,silent:true,style:{text:'Unavailable',fill:textColor,fontSize:12}}]),series};
}
