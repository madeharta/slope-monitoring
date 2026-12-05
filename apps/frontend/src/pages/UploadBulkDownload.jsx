import { useEffect, useRef, useState } from 'react';
import './uploadBulkDownload.css';

const todayWib = () => new Intl.DateTimeFormat('en-CA', {timeZone:'Asia/Jakarta', year:'numeric', month:'2-digit', day:'2-digit'}).format(new Date());
const sizeLabel = n => `${(n / 1048576).toFixed(2)} MiB (${n.toLocaleString('en-US')} bytes)`;
async function jsonResponse(r) {
  const b = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof b.detail === 'string' ? b.detail : `HTTP ${r.status}`);
  return b;
}

export default function UploadBulkDownload({authFetch}) {
  const dialog = useRef(null);
  const busyRef = useRef(false);
  const [devices,setDevices] = useState([]);
  const [device,setDevice] = useState('');
  const [start,setStart] = useState(todayWib);
  const [end,setEnd] = useState(todayWib);
  const [preview,setPreview] = useState(null);
  const [busy,setBusy] = useState(false);
  const [ready,setReady] = useState(false);
  const [error,setError] = useState('');
  const [opened,setOpened] = useState(false);
  useEffect(() => {
    if (!opened) return;
    let alive = true;
    setReady(false); setError('');
    authFetch('/api/v1/uploads/bulk/devices').then(jsonResponse).then(b => {
      if (alive) { setDevices(b.devices || []); setReady(true); }
    }).catch(e => { if (alive) setError(e.message); });
    return () => { alive = false; };
  }, [opened,authFetch]);
  const open = () => { setDevice(''); setPreview(null); setError(''); setOpened(true); dialog.current.showModal(); };
  const close = () => { if (!busyRef.current) { dialog.current.close(); setOpened(false); setPreview(null); } };
  const params = () => { const p = new URLSearchParams({start,end}); if (device) p.set('device_id',device); return p; };
  const run = async download => {
    if (busyRef.current) return;
    busyRef.current = true; setBusy(true); setError('');
    try {
      if (!download) {
        setPreview(null);
        const p = params();
        const result = await jsonResponse(await authFetch(`/api/v1/uploads/bulk/preview?${p}`));
        if (!Number.isSafeInteger(result.archive_bytes) || result.archive_bytes <= 0 || !/^[a-f0-9]{64}$/.test(result.selection)) throw new Error('Invalid archive preview.');
        setPreview({...result, query:p.toString()});
      } else {
        // File picker must run directly from the click before awaiting fetch.
        const name = `MAGRIS_${start}_${end}.zip`;
        const canStream = typeof window.showSaveFilePicker === 'function';
        if (!canStream && preview.archive_bytes > 32 * 1048576) throw new Error('Large downloads require Chrome or Edge with file saving enabled.');
        const handle = canStream ? await window.showSaveFilePicker({suggestedName:name,types:[{description:'ZIP archive',accept:{'application/zip':['.zip']}}]}) : null;
        const p = new URLSearchParams(preview.query); p.set('selection',preview.selection);
        const r = await authFetch(`/api/v1/uploads/bulk/archive?${p}`);
        if (!r.ok) { setPreview(null); await jsonResponse(r); }
        if (!r.headers.get('content-type')?.includes('application/zip') || Number(r.headers.get('content-length')) !== preview.archive_bytes) {
          await r.body?.cancel(); throw new Error('Archive response does not match preview.');
        }
        if (handle) {
          let writer;
          try {
            writer = await handle.createWritable();
            let count = 0;
            const verify = new TransformStream({transform(chunk,controller){
              count += chunk.byteLength;
              if (count > preview.archive_bytes) throw new Error('Archive exceeds preview.');
              controller.enqueue(chunk);
            },flush(){if(count !== preview.archive_bytes) throw new Error('Incomplete archive.');}});
            await r.body.pipeThrough(verify).pipeTo(writer);
          } catch(e) { if(writer) await writer.abort().catch(()=>{}); else await r.body?.cancel().catch(()=>{}); throw e; }
        } else {
          const blob = await r.blob();
          if (blob.size !== preview.archive_bytes) throw new Error('Archive size changed; preview again.');
          const url = URL.createObjectURL(blob);
          const a = document.createElement('a'); a.href=url; a.download=name;
          document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 30000);
        }
        setPreview(null); dialog.current.close(); setOpened(false);
      }
    } catch(e) { if (e.name !== 'AbortError') setError(e.message || 'Download failed.'); }
    finally { busyRef.current=false; setBusy(false); }
  };
  return <>
    <button className="admin-btn" onClick={open}>Bulk Download</button>
    <dialog ref={dialog} className="upload-bulk-dialog" onCancel={e => {e.preventDefault(); close();}}>
      <h2>{preview ? 'Confirm download' : 'Bulk Download'}</h2>
      {!preview ? <form onSubmit={e => {e.preventDefault(); run(false);}}>
        <label>Device<select value={device} disabled={busy || !ready} onChange={e=>setDevice(e.target.value)}><option value="">All devices</option>{devices.map(d=><option key={d} value={d}>{d}</option>)}</select></label>
        <div className="upload-bulk-dates"><label>From date<input type="date" required value={start} disabled={busy} onChange={e=>setStart(e.target.value)}/></label><label>To date<input type="date" required min={start} value={end} disabled={busy} onChange={e=>setEnd(e.target.value)}/></label></div>
        <p className="sub">Upload received date (WIB). Original retained CSV only. </p>
        {error && <div role="alert" className="admin-error">{error}</div>}
        <div className="upload-bulk-actions"><button type="button" className="admin-btn" onClick={close} disabled={busy}>Cancel</button><button type="submit" className="admin-btn" disabled={busy || !ready}>{busy?'Calculating…':'Continue'}</button></div>
      </form> : <>
        <p>Total download size</p><strong className="upload-bulk-size">{sizeLabel(preview.archive_bytes)}</strong>
        {error && <div role="alert" className="admin-error">{error}</div>}
        <div className="upload-bulk-actions"><button className="admin-btn" disabled={busy} onClick={()=>{setPreview(null);setError('');}}>Back</button><button className="admin-btn" disabled={busy} onClick={()=>run(true)}>{busy?'Downloading…':'Download ZIP'}</button></div>
      </>}
    </dialog>
  </>;
}
