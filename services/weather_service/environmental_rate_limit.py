"""Bounded fixed-window quota; shared across workers using a station row lock."""
from fastapi import HTTPException
from services.weather_service.soil_observations import validate_token_format
from services.weather_service.environmental_registry import authorized

async def consume_quota(pool, station_id, token):
    digest = validate_token_format(token)
    async with pool.acquire() as conn:
        async with conn.transaction():
            station = await conn.fetchrow('''SELECT station_id,data_source,is_active,ingest_token_sha256
                FROM public.environmental_stations WHERE ingest_token_sha256=$1 FOR UPDATE''', digest)
            authorized(station,digest,station_id)
            # Obtain database time after lock acquisition, not at transaction start.
            result = await conn.fetchrow('''WITH tick AS (
                SELECT floor(extract(epoch FROM clock_timestamp()) / 60)::bigint AS minute
            ) UPDATE public.environmental_stations s
            SET rate_count=CASE WHEN s.rate_window=tick.minute THEN s.rate_count+1 ELSE 1 END,
                rate_window=tick.minute
            FROM tick WHERE s.station_id=$1 AND
                (s.rate_window<>tick.minute OR s.rate_count<s.requests_per_minute)
            RETURNING s.rate_count''',station_id)
            if result is None:
                raise HTTPException(429,'Station request quota exceeded',headers={'Retry-After':'60'})
    # Commit independently so a failed observation validation cannot refund the quota.
