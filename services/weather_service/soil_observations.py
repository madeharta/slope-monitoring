"""Soil contract and transactional persistence; no operational alarm linkage."""
from datetime import datetime, timezone
import hashlib
import hmac
import math
import re
from typing import Annotated
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

StationId = Annotated[str, Field(strict=True, pattern=r'^[A-Za-z0-9_-]{1,64}$')]

class Observation(BaseModel):
    model_config = ConfigDict(extra='forbid')
    observed_at: datetime
    temperature_c: float
    moisture_pct: float = Field(ge=0, le=100)

    @field_validator('observed_at', mode='before')
    @classmethod
    def timestamp_string(cls, value):
        if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})', value):
            raise ValueError('ISO 8601 timestamp with timezone required')
        return value

    @field_validator('observed_at')
    @classmethod
    def utc(cls, value):
        return value.astimezone(timezone.utc)

    @field_validator('temperature_c', 'moisture_pct', mode='before')
    @classmethod
    def numeric(cls, value):
        if type(value) not in (int, float):
            raise ValueError('finite numeric value required')
        try:
            valid = math.isfinite(value)
        except OverflowError:
            valid = False
        if not valid:
            raise ValueError('finite numeric value required')
        return value

class SingleObservation(Observation):
    station_id: StationId

class BatchObservation(BaseModel):
    model_config = ConfigDict(extra='forbid')
    station_id: StationId
    observations: list[Observation] = Field(min_length=1, max_length=1000)


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode('ascii')).hexdigest()


def validate_token_format(token):
    # Provision using secrets.token_urlsafe(32), never human-chosen passwords.
    if not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
        raise HTTPException(401, 'Invalid device credential')
    return token_digest(token)


async def store(pool, station_id, observations, token):
    digest = validate_token_format(token)
    inserted = 0
    async with pool.acquire() as conn:
        async with conn.transaction():
            # Authenticate credential before resolving requested station; lock
            # the station row to serialize batches and credential rotation.
            station = await conn.fetchrow('''SELECT station_id, station_type, is_active,
                ingest_token_sha256 FROM public.environmental_stations
                WHERE ingest_token_sha256=$1 FOR UPDATE''', digest)
            if not station or not hmac.compare_digest(station['ingest_token_sha256'], digest):
                raise HTTPException(401, 'Invalid device credential')
            if station['station_id'] != station_id or not station['is_active'] or station['station_type'] != 'soil':
                raise HTTPException(403, 'Station access denied')
            for item in observations:
                args = (station_id, item.observed_at, item.temperature_c, item.moisture_pct)
                new_id = await conn.fetchval('''INSERT INTO public.soil_observations
                    (station_id,observed_at,temperature_c,moisture_pct) VALUES ($1,$2,$3,$4)
                    ON CONFLICT (station_id,observed_at) DO NOTHING RETURNING observation_id''', *args)
                if new_id is not None:
                    inserted += 1
                else:
                    old = await conn.fetchrow('''SELECT temperature_c,moisture_pct FROM public.soil_observations
                        WHERE station_id=$1 AND observed_at=$2''', *args[:2])
                    if old is None or (old['temperature_c'], old['moisture_pct']) != args[2:]:
                        raise HTTPException(409, 'Observation conflict; entire request rejected')
    return {'ok': True, 'station_id': station_id, 'received': len(observations),
            'inserted': inserted, 'duplicates': len(observations)-inserted,
            'status': 'accepted'}
