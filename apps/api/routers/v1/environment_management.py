"""Admin-managed environmental registry and generic sensor API. No discovery/scraping."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated
import json
import logging
import math
import os
import secrets
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.routing import APIRoute
from pydantic import Field
from services.weather_service.environmental_rate_limit import consume_quota
from services.weather_service.environmental_registry import StrictModel
from apps.api.dependencies import get_db_pool, require_role
from services.weather_service.soil_observations import StationId, token_digest
from services.weather_service.environmental_registry import (
    Code, TypeDefinition, MetricDefinition, StationDefinition, StationEdit, WUConnection,
    GenericSingle, GenericBatch, store_generic, SchemaDefinition, append_schema, schema_version, schema_metrics, station_health,
)
from services.weather_service.wu_client import fetch_current, WUError

MAX_INGEST_BYTES = 2 * 1024 * 1024

def unique_json_pairs(pairs):
    result={}
    for key,value in pairs:
        if key in result: raise ValueError('Duplicate JSON key')
        result[key]=value
    return result

def strict_json_float(value):
    number=float(value)
    if not math.isfinite(number): raise ValueError('Non-finite number')
    return number


def reject_json_constant(value):
    raise ValueError('Non-finite number')


class IngestionRoute(APIRoute):
    def get_route_handler(self):
        original=super().get_route_handler()
        if self.path not in ('/api/v1/environment/observations','/api/v1/environment/observations/batch') or 'POST' not in self.methods:
            return original
        async def bounded(request):
            if request.headers.get('content-type','').split(';',1)[0].strip().lower() != 'application/json':
                raise HTTPException(415,'application/json required')
            body=bytearray()
            async for chunk in request.stream():
                if len(body)+len(chunk)>MAX_INGEST_BYTES:
                    raise HTTPException(413,'Request body too large')
                body.extend(chunk)
            try:
                json.loads(body,object_pairs_hook=unique_json_pairs,parse_float=strict_json_float,parse_constant=reject_json_constant)
            except (ValueError,UnicodeError,RecursionError):
                raise HTTPException(422,'Invalid JSON or duplicate JSON key') from None
            async def receive():
                return {'type':'http.request','body':bytes(body),'more_body':False}
            return await original(Request(request.scope,receive=receive))
        return bounded

router = APIRouter(prefix='/api/v1/environment', tags=['environment-management'],route_class=IngestionRoute)
admin = require_role('admin')
viewer = require_role('viewer')
STATION_COLS = 'station_id,station_name,station_type,data_source,is_active,expected_interval_seconds,requests_per_minute,metadata::text AS metadata'

def station_dict(row):
    result=dict(row)
    if isinstance(result.get('metadata'),str): result['metadata']=json.loads(result['metadata'])
    return result

async def audit(conn, actor, action, subject, details):
    await conn.execute('''INSERT INTO public.environmental_audit_logs(actor_id,action,subject,details)
      VALUES ($1,$2,$3,$4::text::jsonb)''',str(actor.sub),action,subject,json.dumps(details))


def wu_key():
    # Mount existing WU key in the API as a secret if not already configured.
    value = os.getenv('WU_API_KEY','').strip()
    if not value:
        path = Path(os.getenv('WU_API_KEY_FILE','/run/secrets/wu_api_key'))
        try:
            value = path.read_text().strip()
        except OSError:
            pass
    if not value:
        raise HTTPException(503, 'Weather Underground credential not configured for API')
    return value


async def check_wu(station_id):
    # Match existing collector logging guard: HTTPX logs complete query URLs.
    logging.getLogger('httpx').setLevel(logging.WARNING)
    logging.getLogger('httpcore').setLevel(logging.WARNING)
    try:
        return await fetch_current(station_id.upper(), wu_key())
    except WUError:
        raise HTTPException(502, 'Weather Underground connection failed') from None


@router.get('/types')
async def types(request: Request, user=Depends(viewer)):
    async with get_db_pool(request).acquire() as conn:
        rows = await conn.fetch('SELECT type_code,display_name,data_source FROM public.environmental_station_types ORDER BY display_name')
    return {'ok':True,'types':[dict(r) for r in rows]}


@router.post('/types',status_code=201)
async def create_type(body: TypeDefinition, request: Request, user=Depends(admin)):
    if body.type_code in ('weather','soil'):
        raise HTTPException(409, 'Built-in type already exists')
    async with get_db_pool(request).acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow('''INSERT INTO public.environmental_station_types(type_code,display_name,data_source)
                VALUES ($1,$2,'magris_api') ON CONFLICT DO NOTHING RETURNING type_code,display_name,data_source''',body.type_code,body.display_name)
            if not row:
                raise HTTPException(409,'Sensor type already exists')
            await audit(conn,user,'type.create',body.type_code,body.model_dump())
    return {'ok':True,'type':dict(row)}


@router.get('/types/{type_code}/metrics')
async def metrics(type_code: Code, request: Request, user=Depends(viewer)):
    async with get_db_pool(request).acquire() as conn:
        if not await conn.fetchval('SELECT EXISTS(SELECT 1 FROM public.environmental_station_types WHERE type_code=$1)',type_code):
            raise HTTPException(404,'Sensor type not found')
        rows = await conn.fetch('''SELECT metric_code,display_name,unit,min_value,max_value,qc_min_value,qc_max_value,display_precision,description
            FROM public.environmental_station_metrics WHERE type_code=$1 ORDER BY metric_code''',type_code)
    return {'ok':True,'type_code':type_code,'metrics':[dict(r) for r in rows], 'native_charts':type_code=='weather'}


@router.post('/types/{type_code}/metrics',status_code=201)
async def create_metric(type_code: Code, body: MetricDefinition, request: Request, user=Depends(admin)):
    if type_code == 'weather':
        raise HTTPException(409,'WU uses its native measurements')
    async with get_db_pool(request).acquire() as conn:
        async with conn.transaction():
            # Serialize parameter additions per type; lock through a transaction advisory lock.
            await conn.execute('SELECT pg_advisory_xact_lock(hashtextextended($1::text, 937))',type_code)
            if not await conn.fetchval('SELECT EXISTS(SELECT 1 FROM public.environmental_station_types WHERE type_code=$1)',type_code):
                raise HTTPException(404,'Sensor type not found')
            count = await conn.fetchval('SELECT count(*) FROM public.environmental_station_metrics WHERE type_code=$1',type_code)
            if count >= 32:
                raise HTTPException(409,'Maximum 32 parameters per generic type')
            row = await conn.fetchrow('''INSERT INTO public.environmental_station_metrics
                (type_code,metric_code,display_name,unit,min_value,max_value,qc_min_value,qc_max_value,display_precision,description) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
                ON CONFLICT DO NOTHING RETURNING metric_code,display_name,unit,min_value,max_value,qc_min_value,qc_max_value,display_precision,description''',
                type_code,body.metric_code,body.display_name,body.unit,body.min_value,body.max_value,body.qc_min_value,body.qc_max_value,body.display_precision,body.description)
            if not row:
                raise HTTPException(409,'Metric already exists; historical definition is immutable')
            await audit(conn,user,'metric.create',type_code+'/'+body.metric_code,body.model_dump())
    return {'ok':True,'metric':dict(row)}


@router.post('/stations/test-connection')
async def test_connection(body: WUConnection, user=Depends(admin)):
    result = await check_wu(body.station_id)
    return {'ok':True,'station_id':result['station_id'],'observed_at':result['observed_at'],'qc_status':result['qc_status']}


@router.get('/stations/manage')
async def manage_stations(request: Request, user=Depends(admin)):
    async with get_db_pool(request).acquire() as conn:
        rows = await conn.fetch(f'SELECT {STATION_COLS} FROM public.environmental_stations ORDER BY station_id')
    return {'ok':True,'stations':[station_dict(r) for r in rows]}


@router.get('/stations')
async def active_stations(request: Request, user=Depends(viewer)):
    async with get_db_pool(request).acquire() as conn:
        rows=await conn.fetch(f'SELECT {STATION_COLS} FROM public.environmental_stations WHERE is_active ORDER BY station_id')
    return {'ok':True,'stations':[station_dict(r) for r in rows]}


@router.get('/stations/{station_id}/health')
async def get_health(station_id: StationId, request: Request, user=Depends(viewer)):
    async with get_db_pool(request).acquire() as conn:
        row=await conn.fetchrow('SELECT is_active,data_source,expected_interval_seconds FROM public.environmental_stations WHERE station_id=$1',station_id)
        if not row: raise HTTPException(404,'Station not found')
        if row['data_source']=='weather_underground':
            last=await conn.fetchval('SELECT max(observed_at) FROM public.wu_weather_observations WHERE station_id=$1',station_id)
            basis='observed_at'
        else:
            last=await conn.fetchval('SELECT max(received_at) FROM public.environmental_observations WHERE station_id=$1',station_id)
            basis='received_at'
    return {'ok':True,'station_id':station_id,'status':station_health(row['is_active'],last,row['expected_interval_seconds'],datetime.now(timezone.utc)), 'last_data_at':last,'status_basis':basis,'expected_interval_seconds':row['expected_interval_seconds']}


@router.get('/stations/{station_id}/measurements')
async def get_measurements(station_id: StationId, request: Request, version: int|None=Query(None,ge=1), user=Depends(viewer)):
    async with get_db_pool(request).acquire() as conn:
        row=await conn.fetchrow('SELECT station_type,data_source FROM public.environmental_stations WHERE station_id=$1',station_id)
        if not row: raise HTTPException(404,'Station not found')
        if row['data_source']=='weather_underground': return {'ok':True,'station_id':station_id,'native_charts':True,'measurements':[]}
        current=await schema_version(conn,station_id)
        selected=version if version is not None else current
        if not 1 <= selected <= current: raise HTTPException(404,'Schema not found')
        rows=await schema_metrics(conn,station_id,selected)
    return {'ok':True,'station_id':station_id,'schema_version':selected,'active_schema_version':current,'measurements':[dict(r) for r in rows]}


@router.put('/stations/{station_id}/measurements')
async def update_measurements(station_id: StationId, body: SchemaDefinition, request: Request, user=Depends(admin)):
    async with get_db_pool(request).acquire() as conn:
        async with conn.transaction():
            row=await conn.fetchrow('SELECT station_type,data_source FROM public.environmental_stations WHERE station_id=$1 FOR UPDATE',station_id)
            if not row: raise HTTPException(404,'Station not found')
            if row['data_source']!='magris_api': raise HTTPException(422,'WU uses native measurements')
            version=await append_schema(conn,station_id,row['station_type'],body.measurement_codes,body.expected_schema_version)
            await audit(conn,user,'station.schema.activate',station_id,{'schema_version':version,'measurement_codes':body.measurement_codes})
    return {'ok':True,'station_id':station_id,'schema_version':version,'measurement_codes':body.measurement_codes}


@router.post('/stations',status_code=201)
async def create_station(body: StationDefinition, request: Request, response: Response, user=Depends(admin)):
    pool = get_db_pool(request)
    # No DB connection held while contacting WU.
    async with pool.acquire() as conn:
        source = await conn.fetchval('SELECT data_source FROM public.environmental_station_types WHERE type_code=$1',body.station_type)
        if not source:
            raise HTTPException(404,'Sensor type not found')
        if source == 'magris_api' and not await conn.fetchval('SELECT EXISTS(SELECT 1 FROM public.environmental_station_metrics WHERE type_code=$1)',body.station_type):
            raise HTTPException(409,'Configure measurement parameters first')
    station_id = body.station_id.upper() if source == 'weather_underground' else body.station_id
    if source == 'magris_api' and not body.measurement_codes:
        raise HTTPException(422,'Select station measurements')
    if source == 'weather_underground' and body.measurement_codes:
        raise HTTPException(422,'WU uses its native measurements')
    if source == 'weather_underground':
        await check_wu(station_id)  # enforce fresh verification on registration even if UI tested earlier
    token = secrets.token_urlsafe(32) if source == 'magris_api' else None
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(f'''INSERT INTO public.environmental_stations
                (station_id,station_name,station_type,data_source,is_active,ingest_token_sha256,expected_interval_seconds,metadata)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8::text::jsonb) ON CONFLICT (station_id) DO NOTHING RETURNING {STATION_COLS}''',
                station_id,body.station_name,body.station_type,source,body.is_active,token_digest(token) if token else None,body.expected_interval_seconds,body.metadata.model_dump_json(exclude_none=True))
            if not row:
                raise HTTPException(409,'Station already exists')
            version=await append_schema(conn,station_id,body.station_type,body.measurement_codes,0) if source=='magris_api' else None
            await audit(conn,user,'station.create',station_id,{**station_dict(row),'schema_version':version,'measurement_codes':body.measurement_codes})
    response.headers['Cache-Control']='no-store'
    return {'ok':True,'station':station_dict(row),'schema_version':version, **({'device_key':token} if token else {})}


@router.put('/stations/{station_id}')
async def edit_station(station_id: StationId, body: StationEdit, request: Request, user=Depends(admin)):
    async with get_db_pool(request).acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(f'''UPDATE public.environmental_stations SET station_name=$2,is_active=$3,expected_interval_seconds=COALESCE($4,expected_interval_seconds),metadata=COALESCE($5::text::jsonb,metadata)
                WHERE station_id=$1 RETURNING {STATION_COLS}''',station_id,body.station_name,body.is_active,body.expected_interval_seconds,body.metadata.model_dump_json(exclude_none=True) if body.metadata is not None else None)
            if not row:
                raise HTTPException(404,'Station not found')
            await audit(conn,user,'station.update',station_id,body.model_dump())
    return {'ok':True,'station':station_dict(row)}


@router.post('/stations/{station_id}/rotate-key')
async def rotate_key(station_id: StationId, request: Request, response: Response, user=Depends(admin)):
    token = secrets.token_urlsafe(32)
    async with get_db_pool(request).acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow('''UPDATE public.environmental_stations SET ingest_token_sha256=$2
                WHERE station_id=$1 AND data_source='magris_api' RETURNING station_id''',station_id,token_digest(token))
            if not row:
                raise HTTPException(404,'API sensor station not found')
            await audit(conn,user,'station.rotate_key',station_id,{})
    response.headers['Cache-Control']='no-store'
    return {'ok':True,'station_id':station_id,'device_key':token}


@router.post('/stations/{station_id}/revoke-key')
async def revoke_key(station_id: StationId, request: Request, user=Depends(admin)):
    # Replace with a random undisclosed key and disable the station atomically.
    async with get_db_pool(request).acquire() as conn:
        async with conn.transaction():
            row=await conn.fetchrow('''UPDATE public.environmental_stations SET ingest_token_sha256=$2,is_active=false
                WHERE station_id=$1 AND data_source='magris_api' RETURNING station_id''',station_id,token_digest(secrets.token_urlsafe(32)))
            if not row: raise HTTPException(404,'API sensor station not found')
            await audit(conn,user,'station.revoke_key',station_id,{})
    return {'ok':True,'station_id':station_id,'is_active':False}


@router.get('/audit')
async def audit_history(request: Request, limit: int=Query(100,ge=1,le=200), user=Depends(admin)):
    async with get_db_pool(request).acquire() as conn:
        rows=await conn.fetch('''SELECT audit_id,actor_id,action,subject,details,created_at FROM public.environmental_audit_logs
            ORDER BY audit_id DESC LIMIT $1''',limit)
    return {'ok':True,'entries':[dict(r) for r in rows]}


class RateLimitEdit(StrictModel):
    requests_per_minute: int = Field(ge=1,le=600,strict=True)


@router.put('/stations/{station_id}/rate-limit')
async def edit_rate_limit(station_id: StationId, body: RateLimitEdit, request: Request, user=Depends(admin)):
    async with get_db_pool(request).acquire() as conn:
        async with conn.transaction():
            row=await conn.fetchrow('''UPDATE public.environmental_stations
                SET requests_per_minute=$2 WHERE station_id=$1 AND data_source='magris_api'
                RETURNING station_id,requests_per_minute''',station_id,body.requests_per_minute)
            if not row: raise HTTPException(404,'API sensor station not found')
            await audit(conn,user,'station.rate_limit',station_id,body.model_dump())
    return {'ok':True,**dict(row)}


@router.post('/observations',status_code=201)
async def single(body: GenericSingle, request: Request, response: Response,
                 token: Annotated[str | None,Header(alias='X-Device-Key')]=None):
    await consume_quota(get_db_pool(request),body.station_id,token)
    result = await store_generic(get_db_pool(request),body.station_id,[body],token)
    response.status_code = 201 if result['inserted'] else 200
    return result


@router.post('/observations/batch',status_code=201)
async def batch(body: GenericBatch, request: Request, response: Response,
                token: Annotated[str | None,Header(alias='X-Device-Key')]=None):
    await consume_quota(get_db_pool(request),body.station_id,token)
    result = await store_generic(get_db_pool(request),body.station_id,body.observations,token)
    response.status_code = 201 if result['inserted'] else 200
    return result


@router.get('/observations')
async def history(request: Request,station_id: StationId,from_time: datetime=Query(alias='from'),to_time: datetime=Query(alias='to'),
                  limit: int=Query(1000,ge=1,le=2000),before: datetime|None=Query(None),user=Depends(viewer)):
    if any(t.tzinfo is None for t in (from_time,to_time)+((before,) if before else ())):
        raise HTTPException(422,'Timezone required')
    if not from_time < to_time or to_time-from_time > timedelta(days=366):
        raise HTTPException(422,'Invalid range; maximum 366 days')
    async with get_db_pool(request).acquire() as conn:
        station=await conn.fetchrow('SELECT station_type,data_source FROM public.environmental_stations WHERE station_id=$1',station_id)
        if not station:
            raise HTTPException(404,'Station not found')
        if station['data_source']=='weather_underground':
            raise HTTPException(422,'Use Weather Underground history endpoint')
        select='SELECT observed_at,received_at,schema_version,measurements::text AS measurements,quality_flags::text AS quality_flags FROM public.environmental_observations'
        rows=await conn.fetch(select+''' WHERE station_id=$1 AND observed_at >= $2 AND observed_at < $3
            AND ($4::timestamptz IS NULL OR observed_at < $4) ORDER BY observed_at DESC LIMIT $5''',station_id,from_time,to_time,before,limit+1)
    more=len(rows)>limit
    rows=rows[:limit]
    observations=[{**dict(r),'measurements':json.loads(r['measurements']),'quality_flags':json.loads(r['quality_flags'])} for r in rows]
    return {'ok':True,'station_id':station_id,'observations':observations,'has_more':more,
            'next_before':rows[-1]['observed_at'] if more else None}
