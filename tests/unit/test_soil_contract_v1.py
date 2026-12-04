import asyncio
from contextlib import asynccontextmanager
import pytest
from pydantic import ValidationError
from fastapi import HTTPException
from services.weather_service.soil_observations import SingleObservation, BatchObservation, store, token_digest

TOKEN='a'*43  # synthetic test only; never provision this value
BASE=dict(station_id='TEST-01', observed_at='2026-12-03T22:00:00+07:00', temperature_c=27.4, moisture_pct=42.8)

@pytest.mark.parametrize('field,value', [('temperature_c','27'),('temperature_c',True),('temperature_c',float('nan')),('temperature_c',float('inf')),('temperature_c',[]),('moisture_pct',-1),('moisture_pct',101),('moisture_pct',None),('observed_at','2026-12-03T15:00:00'),('observed_at',123),('station_id',''),('station_id','../x')])
def test_invalid(field,value):
    with pytest.raises(ValidationError): SingleObservation(**(BASE|{field:value}))

def test_single():
    item=SingleObservation(**BASE)
    assert item.observed_at.isoformat()=='2026-12-03T15:00:00+00:00'
    assert SingleObservation(**(BASE|{'temperature_c':-2})).temperature_c==-2

@pytest.mark.parametrize('size',[0,1001])
def test_batch_bounds(size):
    obs={k:v for k,v in BASE.items() if k!='station_id'}
    with pytest.raises(ValidationError): BatchObservation(station_id='TEST-01',observations=[obs]*size)

class Fake:
    def __init__(self): self.rows={}
    @asynccontextmanager
    async def acquire(self): yield self
    @asynccontextmanager
    async def transaction(self):
        old=self.rows.copy()
        try: yield
        except Exception:
            self.rows=old
            raise
    async def fetchrow(self,sql,*args):
        if 'environmental_stations' in sql:
            return dict(station_id='TEST-01',station_type='soil',is_active=True,ingest_token_sha256=token_digest(TOKEN)) if args[0]==token_digest(TOKEN) else None
        v=self.rows.get(args)
        return dict(temperature_c=v[0],moisture_pct=v[1]) if v else None
    async def fetchval(self,sql,*args):
        key=args[:2]
        if key in self.rows: return None
        self.rows[key]=args[2:]
        return len(self.rows)

def test_retry_and_conflict_rollback():
    async def run():
        db=Fake(); item=SingleObservation(**BASE)
        assert (await store(db,'TEST-01',[item,item],TOKEN))['duplicates']==1
        assert (await store(db,'TEST-01',[item],TOKEN))['inserted']==0
        new=SingleObservation(**(BASE|{'observed_at':'2026-12-03T15:05:00Z'}))
        conflict=SingleObservation(**(BASE|{'moisture_pct':50}))
        with pytest.raises(HTTPException) as e: await store(db,'TEST-01',[new,conflict],TOKEN)
        assert e.value.status_code==409 and len(db.rows)==1
    asyncio.run(run())

@pytest.mark.parametrize('station,token,status',[('OTHER',TOKEN,403),('TEST-01','b'*43,401),('TEST-01',None,401)])
def test_station_auth(station,token,status):
    async def run():
        db=Fake()
        with pytest.raises(HTTPException) as e: await store(db,station,[SingleObservation(**BASE)],token)
        assert e.value.status_code==status and not db.rows
    asyncio.run(run())
