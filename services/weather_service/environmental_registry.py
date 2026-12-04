"""Generic numeric observations, including soil, with immutable station schemas."""
from datetime import datetime, timezone, timedelta
from typing import Annotated
import hmac
import math
import json
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator
from services.weather_service.soil_observations import StationId, Observation, validate_token_format

Code = Annotated[str, Field(strict=True, pattern=r'^[a-z][a-z0-9_]{0,63}$')]
MetricCode = Annotated[str, Field(strict=True, pattern=r'^[A-Za-z][A-Za-z0-9_]{0,63}$')]
Name = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=200)]
Unit = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=32)]

class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


def finite(v):
    try:
        if type(v) in (int, float) and math.isfinite(v):
            return float(v)
    except OverflowError:
        pass
    raise ValueError('finite numeric value required')


class TypeDefinition(StrictModel):
    type_code: Code
    display_name: Name


class MetricDefinition(StrictModel):
    metric_code: MetricCode
    display_name: Name
    unit: Unit
    min_value: float | None = None
    max_value: float | None = None

    qc_min_value: float | None = None
    qc_max_value: float | None = None
    display_precision: int = Field(default=2,ge=0,le=10,strict=True)
    description: Name | None = None

    @field_validator('min_value', 'max_value','qc_min_value','qc_max_value', mode='before')
    @classmethod
    def number(cls, value):
        return None if value is None else finite(value)

    @model_validator(mode='after')
    def range_order(self):
        if self.min_value is not None and self.max_value is not None and self.min_value > self.max_value:
            raise ValueError('min_value must be <= max_value')
        if self.qc_min_value is not None and self.qc_max_value is not None and self.qc_min_value > self.qc_max_value:
            raise ValueError('qc_min_value must be <= qc_max_value')
        return self


class StationMetadata(StrictModel):
    manufacturer: Name | None = None
    model: Name | None = None
    serial_number: Name | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    installation_date: str | None = Field(default=None, pattern=r'^\d{4}-\d{2}-\d{2}$')
    installation_depth_m: float | None = Field(default=None, ge=0)
    description: Name | None = None

    @field_validator('latitude','longitude','installation_depth_m',mode='before')
    @classmethod
    def numeric(cls,v):
        return None if v is None else finite(v)

    @field_validator('installation_date')
    @classmethod
    def valid_date(cls,v):
        if v is not None: datetime.strptime(v,'%Y-%m-%d')
        return v

class SchemaDefinition(StrictModel):
    measurement_codes: list[MetricCode] = Field(min_length=1,max_length=32)
    expected_schema_version: int = Field(ge=0,strict=True)

    @field_validator('measurement_codes')
    @classmethod
    def unique_codes(cls,v):
        if len(set(v)) != len(v): raise ValueError('Duplicate measurement code')
        return sorted(v)

class StationDefinition(StrictModel):
    station_id: StationId
    station_name: Name
    station_type: Code
    is_active: bool = Field(default=True, strict=True)
    measurement_codes: list[MetricCode] = Field(default_factory=list,max_length=32)
    expected_interval_seconds: int = Field(default=900,ge=1,le=86400,strict=True)
    metadata: StationMetadata = Field(default_factory=StationMetadata)

    @field_validator('measurement_codes')
    @classmethod
    def unique_codes(cls,v):
        if len(set(v)) != len(v): raise ValueError('Duplicate measurement code')
        return sorted(v)


class StationEdit(StrictModel):
    station_name: Name
    is_active: bool = Field(strict=True)
    expected_interval_seconds: int | None = Field(default=None,ge=1,le=86400,strict=True)
    metadata: StationMetadata | None = None


class WUConnection(StrictModel):
    station_id: StationId


class GenericObservation(StrictModel):
    observed_at: datetime
    measurements: dict[MetricCode, float] = Field(min_length=1, max_length=32)

    @field_validator('observed_at', mode='before')
    @classmethod
    def timestamp(cls, value):
        return Observation.timestamp_string(value)

    @field_validator('observed_at')
    @classmethod
    def utc(cls, value):
        return value.astimezone(timezone.utc)

    @field_validator('measurements', mode='before')
    @classmethod
    def numbers(cls, value):
        if not isinstance(value, dict):
            raise ValueError('measurements must be an object')
        if not 1 <= len(value) <= 32:
            raise ValueError('1–32 measurements required')
        return {k: finite(v) for k, v in value.items()}


class GenericSingle(GenericObservation):
    station_id: StationId


class GenericBatch(StrictModel):
    station_id: StationId
    observations: list[GenericObservation] = Field(min_length=1, max_length=1000)


def validate_metrics(measurements, definitions):
    expected, received = set(definitions), set(measurements)
    if not expected or expected != received:
        raise HTTPException(422, {'error':'MEASUREMENT_SCHEMA_MISMATCH',
            'expected_measurements':sorted(expected),'received_measurements':sorted(received),
            'missing_measurements':sorted(expected-received),'unregistered_measurements':sorted(received-expected)})
    for key, value in measurements.items():
        m = definitions[key]
        if (m['min_value'] is not None and value < m['min_value']) or (m['max_value'] is not None and value > m['max_value']):
            raise HTTPException(422, 'Measurement outside configured range')


def quality_flags(measurements, definitions):
    flags={}
    for code,value in measurements.items():
        m=definitions[code]
        low,high=m.get('qc_min_value'),m.get('qc_max_value')
        if low is not None and value<low: flags[code]='below_expected_range'
        elif high is not None and value>high: flags[code]='above_expected_range'
    return flags


def station_health(active,last_received,interval,now):
    if not active: return 'disabled'
    if last_received is None: return 'no_data'
    elapsed=max(0,(now-last_received).total_seconds())
    return 'online' if elapsed<=interval*1.5 else 'delayed' if elapsed<=interval*3 else 'offline'


async def schema_version(conn, station_id):
    return await conn.fetchval('SELECT COALESCE(MAX(schema_version),0) FROM public.environmental_station_schemas WHERE station_id=$1',station_id)


async def schema_metrics(conn, station_id, version):
    return await conn.fetch('''SELECT m.metric_code,m.display_name,m.unit,m.min_value,m.max_value,m.qc_min_value,m.qc_max_value,m.display_precision,m.description
       FROM public.environmental_station_measurements s JOIN public.environmental_station_metrics m
       ON (m.type_code,m.metric_code)=(s.type_code,s.metric_code)
       WHERE s.station_id=$1 AND s.schema_version=$2 ORDER BY m.metric_code''',station_id,version)


async def append_schema(conn, station_id, type_code, codes, expected_version):
    # Caller must hold station row lock (or have just inserted station in same transaction).
    current = await schema_version(conn,station_id)
    if current != expected_version:
        raise HTTPException(409,'Schema configuration changed; reload and retry')
    if not codes or len(codes)>32 or len(set(codes))!=len(codes):
        raise HTTPException(422,'Select 1–32 unique registered measurements')
    registered = await conn.fetch('''SELECT metric_code FROM public.environmental_station_metrics
        WHERE type_code=$1 AND metric_code=ANY($2::text[])''',type_code,codes)
    if {r['metric_code'] for r in registered} != set(codes):
        raise HTTPException(422,'Measurement not defined for this sensor type')
    version=current+1
    await conn.execute('''INSERT INTO public.environmental_station_schemas(station_id,schema_version,type_code)
       VALUES($1,$2,$3)''',station_id,version,type_code)
    await conn.executemany('''INSERT INTO public.environmental_station_measurements(station_id,schema_version,type_code,metric_code)
       VALUES($1,$2,$3,$4)''',[(station_id,version,type_code,code) for code in codes])
    return version


def authorized(station, digest, station_id):
    if not station or not hmac.compare_digest(station['ingest_token_sha256'], digest):
        raise HTTPException(401, 'Invalid device credential')
    if station['station_id'] != station_id or not station['is_active'] or station['data_source'] != 'magris_api':
        raise HTTPException(403, 'Station access denied')


async def store_generic(pool, station_id, observations, token):
    digest = validate_token_format(token)
    inserted = 0
    async with pool.acquire() as conn:
        async with conn.transaction():
            station = await conn.fetchrow('''SELECT station_id,station_type,data_source,is_active,ingest_token_sha256
              FROM public.environmental_stations WHERE ingest_token_sha256=$1 FOR UPDATE''', digest)
            authorized(station, digest, station_id)
            version = await schema_version(conn,station_id)
            if not version: raise HTTPException(409,'Station measurement schema not configured')
            defs = {m['metric_code']:m for m in await schema_metrics(conn,station_id,version)}
            cutoff = datetime.now(timezone.utc)+timedelta(minutes=5)
            for item in observations:
                if item.observed_at > cutoff: raise HTTPException(422,'Timestamp exceeds future tolerance')
                validate_metrics(item.measurements, defs)
                # API pool has a JSONB codec; binding text and casting explicitly also works with default asyncpg.
                payload = json.dumps(item.measurements, allow_nan=False, sort_keys=True)
                created = await conn.fetchval('''INSERT INTO public.environmental_observations
                  (station_id,observed_at,measurements,schema_version,quality_flags) VALUES ($1,$2,$3::text::jsonb,$4,$5::text::jsonb)
                  ON CONFLICT (station_id,observed_at) DO NOTHING RETURNING true''',station_id,item.observed_at,payload,version,json.dumps(quality_flags(item.measurements,defs)))
                if created:
                    inserted += 1
                else:
                    equal = await conn.fetchval('''SELECT measurements=$3::text::jsonb
                      FROM public.environmental_observations WHERE station_id=$1 AND observed_at=$2''',station_id,item.observed_at,payload)
                    if not equal:
                        raise HTTPException(409, 'Observation conflict; entire request rejected')
    return {'ok':True,'station_id':station_id,'received':len(observations),'inserted':inserted,
            'duplicates':len(observations)-inserted,'status':'accepted','schema_version':version}
