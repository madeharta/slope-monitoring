import asyncio
from contextlib import asynccontextmanager
import json
import pytest
from pydantic import ValidationError
from fastapi import HTTPException
from services.weather_service.environmental_registry import (
    GenericSingle,GenericBatch,MetricDefinition,StationDefinition,TypeDefinition,
    store_generic, validate_metrics, append_schema, SchemaDefinition,
)
from services.weather_service.soil_observations import token_digest

TOKEN='a'*43  # fixture only
BASE={'station_id':'TEST-01','observed_at':'2026-12-03T22:00:00+07:00','measurements':{'pressure_kpa':32.5}}

@pytest.mark.parametrize('value',[{},[],{'pressure_kpa':'32.5'},{'pressure_kpa':True},{'pressure_kpa':None},{'pressure_kpa':float('nan')},{'pressure_kpa':float('inf')},{'Bad-Code':1},{'pressure_kpa':10**400},{f'm{i}':i for i in range(33)}])
def test_invalid_measurements(value):
    with pytest.raises(ValidationError): GenericSingle(**(BASE|{'measurements':value}))

@pytest.mark.parametrize('value',['2026-12-03T15:00:00',123,None])
def test_timestamp(value):
    with pytest.raises(ValidationError): GenericSingle(**(BASE|{'observed_at':value}))

@pytest.mark.parametrize('value',['../etc','A B',' TEST-01',''])
def test_id(value):
    with pytest.raises(ValidationError): GenericSingle(**(BASE|{'station_id':value}))

@pytest.mark.parametrize('size',[0,1001])
def test_batch_size(size):
    with pytest.raises(ValidationError): GenericBatch(station_id='TEST-01',observations=[{k:v for k,v in BASE.items() if k!='station_id'}]*size)

@pytest.mark.parametrize('data',[{'min_value':4,'max_value':2},{'min_value':True},{'min_value':'0'},{'unit':'   '}])
def test_metric_definition(data):
    with pytest.raises(ValidationError): MetricDefinition(**({'metric_code':'pressure_kpa','display_name':'Pressure','unit':'kPa'}|data))


def test_type_definition():
    assert TypeDefinition(type_code='piezometer',display_name=' Piezometer ').display_name=='Piezometer'
    with pytest.raises(ValidationError): TypeDefinition(type_code='bad/type',display_name='Bad')
    with pytest.raises(ValidationError): StationDefinition(station_id='x',station_name=' ',station_type='soil')


def test_normalize_and_range():
    item=GenericSingle(**BASE)
    assert item.observed_at.isoformat()=='2026-12-03T15:00:00+00:00'
    defs={'pressure_kpa':{'min_value':0,'max_value':100}}
    validate_metrics(item.measurements,defs)
    for invalid in ({'pressure_kpa':101},{'unknown':1}):
        with pytest.raises(HTTPException) as e: validate_metrics(invalid,defs)
        assert e.value.status_code==422


class FakePool:
    def __init__(self,typ='piezometer',active=True):
        self.rows={}; self.soil={}; self.typ=typ; self.active=active; self.version=1; self.codes=['temperature_c','moisture_pct'] if typ=='soil' else ['pressure_kpa']
    @asynccontextmanager
    async def acquire(self): yield self
    @asynccontextmanager
    async def transaction(self):
        old=self.rows.copy(); soil=self.soil.copy()
        try: yield
        except Exception:
            self.rows=old; self.soil=soil; raise
    async def fetchrow(self,sql,*args):
        if 'environmental_stations' in sql:
            return dict(station_id='TEST-01',station_type=self.typ,data_source='magris_api',is_active=self.active,ingest_token_sha256=token_digest(TOKEN)) if args[0]==token_digest(TOKEN) else None
        if 'soil_observations' in sql:
            v=self.soil.get(args); return {'temperature_c':v[0],'moisture_pct':v[1]} if v else None
        raise AssertionError(sql)
    async def fetch(self,sql,*args):
        assert 'environmental_station_metrics' in sql
        return [{'metric_code':c,'min_value':None if c=='temperature_c' else 0,'max_value':None if c=='temperature_c' else 100} for c in self.codes]
    async def fetchval(self,sql,*args):
        if 'MAX(schema_version)' in sql: return self.version
        if 'INSERT INTO public.environmental_observations' in sql:
            key=args[:2]
            if key in self.rows: return None
            self.rows[key]=json.loads(args[2]); return True
        if 'SELECT measurements=' in sql:
            return self.rows.get(args[:2])==json.loads(args[2])
        if 'INSERT INTO public.soil_observations' in sql:
            key=args[:2]
            if key in self.soil: return None
            self.soil[key]=args[2:]; return len(self.soil)
        raise AssertionError(sql)


def test_atomic_retries_and_conflicts():
    async def run():
        db=FakePool(); a=GenericSingle(**BASE)
        r=await store_generic(db,'TEST-01',[a,a],TOKEN); assert r['inserted']==1 and r['duplicates']==1
        assert (await store_generic(db,'TEST-01',[a],TOKEN))['inserted']==0
        b=GenericSingle(**(BASE|{'observed_at':'2026-12-03T15:01:00Z'}))
        c=GenericSingle(**(BASE|{'measurements':{'pressure_kpa':33}}))
        with pytest.raises(HTTPException) as e: await store_generic(db,'TEST-01',[b,c],TOKEN)
        assert e.value.status_code==409 and len(db.rows)==1
        bad=GenericSingle(**(BASE|{'observed_at':'2026-12-03T15:02:00Z','measurements':{'pressure_kpa':101}}))
        with pytest.raises(HTTPException) as e: await store_generic(db,'TEST-01',[b,bad],TOKEN)
        assert e.value.status_code==422 and len(db.rows)==1
    asyncio.run(run())

@pytest.mark.parametrize('sid,token,active,status',[('OTHER',TOKEN,True,403),('TEST-01','b'*43,True,401),('TEST-01',None,True,401),('TEST-01',TOKEN,False,403)])
def test_auth(sid,token,active,status):
    async def run():
        db=FakePool(active=active)
        with pytest.raises(HTTPException) as e: await store_generic(db,sid,[GenericSingle(**BASE)],token)
        assert e.value.status_code==status and not db.rows
    asyncio.run(run())


def test_soil_unified_storage():
    async def run():
        db=FakePool(typ='soil')
        item=GenericSingle(**(BASE|{'measurements':{'temperature_c':27.4,'moisture_pct':42.8}}))
        assert (await store_generic(db,'TEST-01',[item],TOKEN))['inserted']==1
        assert (await store_generic(db,'TEST-01',[item],TOKEN))['duplicates']==1
        assert len(db.rows)==1 and not db.soil
        with pytest.raises(HTTPException) as e: await store_generic(db,'TEST-01',[GenericSingle(**BASE)],TOKEN)
        assert e.value.status_code==422
    asyncio.run(run())

@pytest.mark.parametrize('codes,accepted', [(['AA','BB'],True),(['BB','AA'],True),(['AA','CC'],False),(['AA'],False),(['AA','BB','CC'],False),([],False)])
def test_exact_station_match(codes,accepted):
    defs={c:{'min_value':None,'max_value':None} for c in ('AA','BB')}
    if accepted: validate_metrics(dict.fromkeys(codes,1),defs)
    else:
        with pytest.raises(HTTPException) as e: validate_metrics(dict.fromkeys(codes,1),defs)
        assert e.value.status_code==422
        assert e.value.detail['error']=='MEASUREMENT_SCHEMA_MISMATCH'


def test_new_version_requires_new_exact_set():
    async def run():
        db=FakePool(); db.codes=['AA','BB']
        first=GenericSingle(**(BASE|{'measurements':{'AA':1,'BB':2}}))
        assert (await store_generic(db,'TEST-01',[first],TOKEN))['schema_version']==1
        db.version=2; db.codes=['AA','BB','CC']
        with pytest.raises(HTTPException) as e: await store_generic(db,'TEST-01',[first],TOKEN)
        assert e.value.status_code==422
        next_=GenericSingle(**(BASE|{'observed_at':'2026-12-03T15:01:00Z','measurements':{'AA':1,'BB':2,'CC':3}}))
        assert (await store_generic(db,'TEST-01',[next_],TOKEN))['schema_version']==2
        assert len(db.rows)==2
    asyncio.run(run())


def test_duplicate_schema_codes():
    with pytest.raises(ValidationError): SchemaDefinition(measurement_codes=['AA','AA'],expected_schema_version=0)


def test_quality_flags_not_hard_rejection():
    from services.weather_service.environmental_registry import quality_flags
    defs={'AA':{'min_value':0,'max_value':100,'qc_min_value':20,'qc_max_value':80}}
    validate_metrics({'AA':90},defs)
    assert quality_flags({'AA':90},defs)=={'AA':'above_expected_range'}
    assert quality_flags({'AA':10},defs)=={'AA':'below_expected_range'}
    assert quality_flags({'AA':50},defs)=={}


@pytest.mark.parametrize('active,elapsed,status',[(False,0,'disabled'),(True,None,'no_data'),(True,90,'online'),(True,91,'delayed'),(True,181,'offline')])
def test_health(active,elapsed,status):
    from datetime import datetime,timezone,timedelta
    from services.weather_service.environmental_registry import station_health
    now=datetime.now(timezone.utc)
    assert station_health(active,now-timedelta(seconds=elapsed) if elapsed is not None else None,60,now)==status


def test_append_schema_and_stale_edit():
    class SchemaDB:
        version=0
        registered={'AA','BB','CC'}
        history={}
        async def fetchval(self,sql,*args): return self.version
        async def fetch(self,sql,*args): return [{'metric_code':c} for c in args[1] if c in self.registered]
        async def execute(self,sql,*args): self.version=args[1]
        async def executemany(self,sql,args): self.history[self.version]=[a[3] for a in args]
    async def run():
        db=SchemaDB()
        assert await append_schema(db,'A','soil',['AA','BB'],0)==1
        with pytest.raises(HTTPException) as e: await append_schema(db,'A','soil',['AA','ZZ'],1)
        assert e.value.status_code==422 and db.version==1
        assert await append_schema(db,'A','soil',['AA','BB','CC'],1)==2
        assert db.history=={1:['AA','BB'],2:['AA','BB','CC']}
        with pytest.raises(HTTPException) as e: await append_schema(db,'A','soil',['AA'],1)
        assert e.value.status_code==409 and db.version==2
    asyncio.run(run())
