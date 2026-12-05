"""Disk-backed bounded export of retained CSVs. ZIP_STORED, exact preview."""
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
import os
import re
import shutil
import tempfile
import zipfile

# Keep classic ZIP layout for an exact preview; ZIP64 writer is enabled.
MAX_BYTES = int(os.getenv('MAGRIS_BULK_MAX_BYTES', str(2**31-1)))
MAX_FILES = int(os.getenv('MAGRIS_BULK_MAX_FILES', '50000'))
RESERVE = int(os.getenv('MAGRIS_BULK_DISK_RESERVE', str(5*2**30)))
BATCH_BYTES = 16*2**20
MAX_SINGLE = 64*2**20
SPOOL = tempfile.gettempdir()
WIB = timezone(timedelta(hours=7))
if not (22 < MAX_BYTES <= zipfile.ZIP64_LIMIT and 1 <= MAX_FILES <= 50000 and RESERVE >= 2**30):
    raise RuntimeError('Invalid bulk export safety configuration')


def bounds(start: date, end: date):
    if end < start or end == date.max or start == date.min:
        raise ValueError('Invalid date range.')
    return datetime.combine(start, time.min, WIB), datetime.combine(end+timedelta(days=1), time.min, WIB)


def manifest(rows):
    if not rows:
        raise ValueError('No retained CSV files in this range.')
    if len(rows) > MAX_FILES:
        raise ValueError('Too many files; choose a shorter date range.')
    entries=[]
    for i,row in enumerate(rows):
        name=re.sub(r'[^A-Za-z0-9._-]', '_', row['file_name'])[:180]
        if not name.lower().endswith('.csv'):
            name += '.csv'
        size=row['byte_length']; digest=row['sha256']
        if not isinstance(size,int) or not 0 <= size <= MAX_SINGLE or not isinstance(digest,str) or not re.fullmatch('[a-f0-9]{64}',digest):
            raise ValueError('Unsupported retained CSV metadata or individual file exceeds 64 MiB.')
        entries.append((row['file_name'],f'{i+1:05d}_{name}',size,digest))
    size=22+sum(e[2]+76+2*len(e[1]) for e in entries)
    if size > MAX_BYTES:
        raise ValueError('Archive exceeds configured size limit; choose a shorter date range.')
    token=hashlib.sha256(json.dumps(entries,separators=(',',':')).encode()).hexdigest()
    return entries,size,token


def check_disk(required):
    if shutil.disk_usage(SPOOL).free < RESERVE+required:
        raise ValueError('Insufficient export disk space; try a smaller range later.')


async def select_metadata(conn,start,end,device):
    return await conn.fetch('''SELECT u.file_name, p.byte_length, p.sha256
        FROM file_uploads u JOIN file_upload_payloads p USING (file_name)
        WHERE u.received_at >= $1 AND u.received_at < $2
        AND ($3::text IS NULL OR u.device_id = $3)
        AND lower(right(u.file_name, 4)) = '.csv'
        ORDER BY u.received_at, u.file_name LIMIT $4''',start,end,device,MAX_FILES+1)


def batches(entries):
    batch=[]; total=0
    for e in entries:
        if batch and (total+e[2]>BATCH_BYTES or len(batch)>=128):
            yield batch; batch=[]; total=0
        batch.append(e); total+=e[2]
    if batch: yield batch


async def build_archive(conn, entries, size, out):
    with zipfile.ZipFile(out,'w',compression=zipfile.ZIP_STORED,allowZip64=True) as z:
        for batch in batches(entries):
            check_disk(max(0,size-out.tell()))
            rows=await conn.fetch('SELECT file_name, payload FROM file_upload_payloads WHERE file_name = ANY($1::text[])',[e[0] for e in batch])
            payloads={r['file_name']:r['payload'] for r in rows}
            for original,name,n,digest in batch:
                payload=payloads.get(original)
                if payload is None or len(payload)!=n or hashlib.sha256(payload).hexdigest()!=digest:
                    raise ValueError('Retained CSV integrity check failed; preview again.')
                z.writestr(name,payload)
            del payloads,rows,payload
    if out.tell()!=size:
        raise ValueError('Archive size verification failed.')
    out.seek(0)
