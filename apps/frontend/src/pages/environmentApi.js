export const ENV = '/api/v1/environment';
export const stationPath = id => `/stations/${encodeURIComponent(id)}`;
export const typePath = code => `/types/${encodeURIComponent(code)}/metrics`;
export async function envRequest(fetcher, path, {method='GET', body, signal}={}) {
  const response=await fetcher(ENV+path,{method,signal,...(body===undefined?{}:{headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})});
  const data=await response.json().catch(()=>null);
  if (!response.ok || !data?.ok) {
    const d=data?.detail;
    throw Error(typeof d==='string'?d:Array.isArray(d)?d.map(x=>`${(x.loc||[]).join('.')}: ${x.msg}`).join('; '):`Request failed (HTTP ${response.status})`);
  }
  return data;
}
export function metricSelection(form) {return form.getAll('measurement_codes').map(String).sort();}
export function metricBody(form) {
  const result={metric_code:form.get('metric_code').trim(),display_name:form.get('display_name').trim(),unit:form.get('unit').trim(),display_precision:Number(form.get('display_precision'))};
  for(const key of ['min_value','max_value','qc_min_value','qc_max_value']) {const v=form.get(key);if(v!==null&&v!=='')result[key]=Number(v);}
  if(form.get('description')?.trim())result.description=form.get('description').trim();
  return result;
}
export const metadataFields=[['manufacturer','Manufacturer'],['model','Model'],['serial_number','Serial number'],['latitude','Latitude','number'],['longitude','Longitude','number'],['installation_date','Installation date','date'],['installation_depth_m','Installation depth (m)','number'],['description','Description']];
export function metadataBody(form) {return Object.fromEntries(metadataFields.flatMap(([key,,type])=>{const v=form.get(key);return v==null||v===''?[]:[[key,type==='number'?Number(v):String(v).trim()]];}));}
export function chartPoints(rows,code) {return [...rows].sort((a,b)=>Date.parse(a.observed_at)-Date.parse(b.observed_at)).map(r=>[r.observed_at,typeof r.measurements?.[code]==='number'&&Number.isFinite(r.measurements[code])?r.measurements[code]:null]);}
export async function loadGenericHistory(fetcher,id,from,to,signal,maxRows=10000) {
  let before=null,rows=[];
  while(rows.length<maxRows){
    const q=new URLSearchParams({station_id:id,from,to,limit:String(Math.min(2000,maxRows-rows.length))});if(before)q.set('before',before);
    const d=await envRequest(fetcher,`/observations?${q}`,{signal});
    if(d.station_id!==id||!Array.isArray(d.observations))throw Error('Station history response mismatch');
    rows.push(...d.observations);
    if(!d.has_more)return {rows,truncated:false};
    if(!d.next_before||d.next_before===before||!d.observations.length)throw Error('Invalid history cursor');
    before=d.next_before;
  }
  return {rows,truncated:true};
}
