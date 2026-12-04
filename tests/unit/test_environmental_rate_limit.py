import asyncio
from contextlib import asynccontextmanager
import pytest
from fastapi import HTTPException
from services.weather_service.environmental_rate_limit import consume_quota
from services.weather_service.soil_observations import token_digest

KEY='A'*43
class Fake:
    def __init__(self):
        self.count=0; self.limit=2; self.active=True; self.source='magris_api'; self.calls=0; self.lock=asyncio.Lock()
    @asynccontextmanager
    async def acquire(self): yield self
    @asynccontextmanager
    async def transaction(self):
        async with self.lock: yield
    async def fetchrow(self,sql,*args):
        if 'FOR UPDATE' in sql:
            if args[0]!=token_digest(KEY): return None
            return dict(station_id='A',data_source=self.source,is_active=self.active,ingest_token_sha256=token_digest(KEY))
        assert 'clock_timestamp()' in sql
        self.calls+=1
        if self.count>=self.limit: return None
        self.count+=1
        return dict(rate_count=self.count)

def test_quota_and_retry_after():
    async def run():
        db=Fake()
        await consume_quota(db,'A',KEY)
        await consume_quota(db,'A',KEY)
        with pytest.raises(HTTPException) as e: await consume_quota(db,'A',KEY)
        assert e.value.status_code==429 and e.value.headers['Retry-After']=='60'
    asyncio.run(run())

@pytest.mark.parametrize('station,key,active,source,status',[('B',KEY,True,'magris_api',403),('A','B'*43,True,'magris_api',401),('A',KEY,False,'magris_api',403),('A',KEY,True,'weather_underground',403)])
def test_no_quota_on_unauthorized(station,key,active,source,status):
    async def run():
        db=Fake(); db.active=active; db.source=source
        with pytest.raises(HTTPException) as e: await consume_quota(db,station,key)
        assert e.value.status_code==status and db.calls==0
    asyncio.run(run())

def test_concurrent_calls():
    async def run():
        db=Fake()
        results=await asyncio.gather(*(consume_quota(db,'A',KEY) for _ in range(10)),return_exceptions=True)
        assert results.count(None)==2
        assert sum(isinstance(x,HTTPException) and x.status_code==429 for x in results)==8
    asyncio.run(run())
