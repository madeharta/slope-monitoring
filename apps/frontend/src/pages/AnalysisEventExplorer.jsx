import {useEffect,useMemo,useRef,useState} from 'react';
import * as echarts from 'echarts';
import {useStore} from '../store';
import {selectEvents,timeMs,finite,formatWib,makeMotionChartOption,buildMotionHoverIndex,motionHoverAt} from './analysisEventData.js';
import {estimateMotion,splitRecording,chartMotionSeries,loadEventRecordings,measurementDomain,latestRecordBounds} from './analysisMotion.js';
import './analysisEventExplorer.css';

function MotionCharts({domain,focus,panels}){
 const ref=useRef(null),chart=useRef(null);const variant=useStore(s=>s.variant);const [columns,setColumns]=useState(2);
 const [hover,setHover]=useState(null);
 const hoverIndex=useMemo(()=>buildMotionHoverIndex(panels),[panels]);
 useEffect(()=>{const c=echarts.init(ref.current);chart.current=c;const resize=()=>{setColumns(ref.current.clientWidth<760?1:2);c.resize();};const observer=new ResizeObserver(resize);observer.observe(ref.current);resize();return()=>{observer.disconnect();c.dispose();chart.current=null;};},[]);
 useEffect(()=>{const css=getComputedStyle(ref.current);const c=chart.current;c?.setOption(makeMotionChartOption({domain,focus,panels,columns,textColor:css.getPropertyValue('--ink').trim()||'#777',gridColor:css.getPropertyValue('--line').trim()||'#ccc'}),true);c?.dispatchAction({type:'dataZoom',dataZoomIndex:0,startValue:focus.from,endValue:focus.to});},[domain,focus,panels,variant,columns]);
 useEffect(()=>{
  const c=chart.current;if(!c)return;const zr=c.getZr();let frame=0;
  const clear=()=>{if(frame)cancelAnimationFrame(frame);frame=0;setHover(null);};
  const move=e=>{
   const point=[e.offsetX,e.offsetY];if(frame)cancelAnimationFrame(frame);
   frame=requestAnimationFrame(()=>{
    frame=0;const i=panels.findIndex((_,j)=>c.containPixel({gridIndex:j},point));
    if(i<0){setHover(null);return;}
    const t=c.convertFromPixel({gridIndex:i},point)?.[0];
    const next=motionHoverAt(hoverIndex,t);
    setHover(old=>old?.timestamp===next?.timestamp?old:next);
   });
  };
  zr.on('mousemove',move);zr.on('globalout',clear);c.on('datazoom',clear);clear();
  return()=>{if(frame)cancelAnimationFrame(frame);zr.off('mousemove',move);zr.off('globalout',clear);c.off('datazoom',clear);};
 },[hoverIndex,panels,domain,focus,columns,variant]);
 return <div className="analysis-motion-wrap">
  <div ref={ref} className="analysis-event-chart analysis-motion-chart" style={{height:columns===1?1090:570}} role="img" aria-label="Synchronized acceleration, estimated velocity, dynamic displacement and vibration"/>
  {hover&&panels.map((p,i)=><div key={i} className="analysis-motion-hover" aria-label={`${p.title} (${p.unit})`} style={{top:Math.floor(i/columns)*255+230,left:columns===1?76:i%2===0?64:'56%',right:columns===1?24:i%2===0?'52%':24}}>
   <span className="analysis-hover-time">{formatWib(hover.timestamp,true)}</span>
   <span className="analysis-hover-values">{hover.panels[i].map(({name,value},j)=><span key={name}><b style={{color:i===3?'#8b83cf':['#4ba3e3','#e6a34d','#55b9a0'][j]}}>{name}</b> {finite(value)?value.toFixed(4):'—'}</span>)}</span>
  </div>)}
 </div>;
}
export default function AnalysisEventExplorer({events,catalogCount,scope,range,authFetch,referenceWaveforms,syntheticWaveform}){
 const [sensor,setSensor]=useState('adxl355');
 const choices=useMemo(()=>selectEvents(events,scope,range),[events,scope,range]);
 const [state,setState]=useState({loading:true,records:[],failed:0,limited:false});
 useEffect(()=>{
  const controller=new AbortController();let active=true;
  setState({loading:true,records:[],failed:0,limited:false});
  loadEventRecordings({choices,source:scope.source,authFetch,referenceWaveforms,syntheticWaveform,signal:controller.signal})
   .then(result=>{if(active&&!controller.signal.aborted)setState(result);});
  return()=>{active=false;controller.abort();};
 },[choices,scope.source,authFetch,referenceWaveforms,syntheticWaveform]);
 const estimates=useMemo(()=>state.records.map(m=>estimateMotion(m.rows,sensor,m)),[state.records,sensor]);
 const segments=useMemo(()=>estimates.map(x=>x.segments.map(s=>s.rows)),[estimates]);
 // Use the same inferred plot coordinate for the repaired sample in all four charts.
 // Keep the persisted acceleration values and original timestamp; never rewrite API data.
 const rawSegments=useMemo(()=>state.records.map((m,i)=>{
  const repaired=new Map(estimates[i]?.rows.filter(r=>r.timing_basis==='inferred_bracketed_1ms').map(r=>[r.sample_index,r.timestamp_utc])||[]);
  return splitRecording(m.rows.map(r=>repaired.has(r.sample_index)?{...r,original_timestamp_utc:r.timestamp_utc,timestamp_utc:repaired.get(r.sample_index)}:r)).segments;
 }),[state.records,estimates]);
 const domain=useMemo(()=>measurementDomain(state.records,[],range),[state.records,range]);
 const focus=useMemo(()=>domain?latestRecordBounds(state.records,domain):null,[state.records,domain]);
 const panels=useMemo(()=>{
  const acceleration=chartMotionSeries(rawSegments,sensor,'acceleration',range);
  // Baseline traces use the actual mean of the screened initial interval of each eligible segment.
  const colors=['#4ba3e3','#e6a34d','#55b9a0'];
  for(let i=0;i<3;i++)for(let rec=0;rec<estimates.length;rec++){
   const data=[];for(const s of estimates[rec].segments){
    const from=timeMs(range?.from),to=timeMs(range?.to);
    const lo=Math.max(finite(from)?from:-Infinity,s.baseline.from),hi=Math.min(finite(to)?to:Infinity,timeMs(s.rows.at(-1).timestamp_utc));
    if(lo>hi)continue;if(data.length)data.push([lo,null]);
    const firstMid=s.baseline.center;
    const lastMid=s.endBaseline?(s.endBaseline.from+s.endBaseline.to)/2:firstMid;
    const at=t=>{const w=s.endBaseline?Math.max(0,Math.min(1,(t-firstMid)/(lastMid-firstMid))):0;return s.baseline.xyz[i]+w*((s.endBaseline?.xyz[i]??s.baseline.xyz[i])-s.baseline.xyz[i]);};
    for(const t of [...new Set([lo,firstMid,lastMid,hi].filter(t=>t>=lo&&t<=hi))].sort((a,b)=>a-b))data.push([t,at(t)]);
   }if(data.length)acceleration.push({id:`baseline-${rec}-${i}`,name:`Baseline ${'XYZ'[i]}`,color:colors[i],baseline:true,data});
  }
  return [{title:'Raw acceleration',unit:'m/s²',series:acceleration},
   {title:'Estimated velocity' ,unit:'mm/s',series:chartMotionSeries(segments,sensor,'velocity',range)},
   {title:'Estimated dynamic displacement' ,unit:'mm',series:chartMotionSeries(segments,sensor,'displacement',range)},
   {title:'Estimated resultant vibration velocity' ,unit:'mm/s',series:chartMotionSeries(segments,sensor,'vibration',range)}];
 },[rawSegments,segments,estimates,sensor,range]);
 const blocked=estimates.filter(x=>!x.rows.length).length;
 const inferred=estimates.some(x=>x.rows.length&&x.timing?.repairedIndices.length);
 const partial=estimates.some(x=>x.rows.length&&x.blocked>0);
 return <section className="panel sensor-event-panel sensor-v2-event analysis-event-explorer"><h2>Event Explorer</h2>
 <div className="analysis-event-options"><label><span>Sensor</span><select value={sensor} onChange={e=>setSensor(e.target.value)}><option value="adxl355">ADXL355</option><option value="mpu9250">MPU9250</option></select></label></div>
 {state.loading&&<p className="analysis-event-note" role="status">Loading measurements…</p>}
 <span hidden data-recordings={state.records.length} data-failed={state.failed} data-catalog-partial={false} data-sample-limited={state.limited} data-blocked={blocked} data-estimated-timing={inferred} data-partial-motion={partial}/>
 {!state.loading&&(state.failed>0||state.limited)&&<p role="status" className="analysis-event-note">{state.failed>0?`${state.failed} recording(s) could not be loaded completely. `:''}{state.limited?'Sample display budget reached. Narrow the selected time range.':''}</p>}
 {!state.loading&&domain&&focus&&<MotionCharts domain={domain} focus={focus} panels={panels}/>}
 {!state.loading&&!domain&&<p role="status">No recordings in range.</p>}

 </section>;
}
