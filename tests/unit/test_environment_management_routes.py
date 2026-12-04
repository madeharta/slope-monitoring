"""HTTP-level RBAC and registration tests with real MAGRIS dependencies, fake DB/WU."""
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from common.errors import AppError
from common.security import TokenPayload
from apps.api.dependencies import get_current_user
from apps.api.routers.v1 import environment_management as routes
from services.weather_service.soil_observations import token_digest

PREFIX='/api/v1/environment'


def app_for(role, pool=None):
    app=FastAPI()
    app.include_router(routes.router)
    app.state.db_pool=pool
    @app.exception_handler(AppError)
    async def handle_error(request, exc):
        return JSONResponse(status_code=exc.status_code,content=exc.to_envelope())
    if role:
        app.dependency_overrides[get_current_user]=lambda: TokenPayload(sub='qa-admin',role=role,mfa_verified=True)
    return TestClient(app)


@pytest.mark.parametrize('role,status',[(None,401),('viewer',403),('operator',403)])
@pytest.mark.parametrize('method,path,body',[
    ('POST','/types',{'type_code':'piezometer','display_name':'Piezometer'}),
    ('POST','/types/piezometer/metrics',{'metric_code':'pressure_kpa','display_name':'Pressure','unit':'kPa'}),
    ('POST','/stations',{'station_id':'QA-STATION','station_name':'QA','station_type':'soil'}),
    ('PUT','/stations/QA-STATION',{'station_name':'QA','is_active':False}),
    ('POST','/stations/QA-STATION/rotate-key',None),
    ('POST','/stations/QA-STATION/revoke-key',None),
    ('POST','/stations/test-connection',{'station_id':'IBANDU103'}),
    ('GET','/stations/manage',None),('GET','/audit',None),
    ('PUT','/stations/QA-STATION/measurements',{'measurement_codes':['AA'],'expected_schema_version':1}),
])
def test_non_admin_denied(role,status,method,path,body):
    with app_for(role) as client:
        r=client.request(method,PREFIX+path,json=body)
        assert r.status_code==status,r.text


class FakeRegistry:
    def __init__(self,source='magris_api',configured=True):
        self.source=source; self.configured=configured; self.rows={}; self.audit=[]; self.versions={}
    @asynccontextmanager
    async def acquire(self): yield self
    @asynccontextmanager
    async def transaction(self): yield self
    async def fetchval(self,sql,*args):
        if 'MAX(schema_version)' in sql: return self.versions.get(args[0],0)
        if 'SELECT data_source' in sql: return self.source
        if 'SELECT EXISTS' in sql: return self.configured
        raise AssertionError(sql)
    async def fetchrow(self,sql,*args):
        if 'INSERT INTO public.environmental_stations' in sql:
            sid,name,typ,source,active,digest,interval,metadata=args
            if sid in self.rows: return None
            self.rows[sid]={'station_id':sid,'station_name':name,'station_type':typ,'data_source':source,'is_active':active,'ingest_token_sha256':digest}
            return {k:v for k,v in self.rows[sid].items() if k!='ingest_token_sha256'}
        if 'SET ingest_token_sha256' in sql:
            sid,digest=args
            if sid not in self.rows or self.rows[sid]['data_source']!='magris_api':return None
            self.rows[sid]['ingest_token_sha256']=digest
            return {'station_id':sid}
        raise AssertionError(sql)
    async def fetch(self,sql,*args):
        if 'metric_code=ANY' in sql: return [{'metric_code':c} for c in args[1]]
        raise AssertionError(sql)
    async def executemany(self,sql,args):
        assert 'environmental_station_measurements' in sql
    async def execute(self,sql,*args):
        if 'INSERT INTO public.environmental_station_schemas' in sql:
            self.versions[args[0]]=args[1]; return
        assert 'environmental_audit_logs' in sql
        self.audit.append(args)


def test_register_and_rotate():
    db=FakeRegistry()
    with app_for('admin',db) as client:
        body={'station_id':'QA-STATION','station_name':'QA','station_type':'piezometer','measurement_codes':['pressure_kpa']}
        response=client.post(PREFIX+'/stations',json=body)
        assert response.status_code==201,response.text
        first=response.json()['device_key']
        assert len(first)==43 and db.rows['QA-STATION']['ingest_token_sha256']==token_digest(first)
        assert 'ingest_token_sha256' not in response.json()['station']
        assert response.headers['Cache-Control']=='no-store'
        assert client.post(PREFIX+'/stations',json=body).status_code==409
        response=client.post(PREFIX+'/stations/QA-STATION/rotate-key')
        assert response.status_code==200,response.text
        second=response.json()['device_key']
        assert first!=second and db.rows['QA-STATION']['ingest_token_sha256']==token_digest(second)
        assert first not in str(db.audit) and second not in str(db.audit)
        assert token_digest(first) not in str(db.audit) and token_digest(second) not in str(db.audit)


def test_wu_requires_verified_connection(monkeypatch):
    db=FakeRegistry(source='weather_underground')
    calls=[]
    async def fail(station):
        calls.append(station)
        raise HTTPException(502,'Weather Underground connection failed')
    monkeypatch.setattr(routes,'check_wu',fail)
    with app_for('admin',db) as client:
        body={'station_id':'ibandu999','station_name':'QA','station_type':'weather'}
        assert client.post(PREFIX+'/stations',json=body).status_code==502
        assert not db.rows
    async def success(station):
        calls.append(station)
        return {'station_id':station.upper(),'observed_at':datetime(2026,12,3,15,tzinfo=timezone.utc),'qc_status':1}
    monkeypatch.setattr(routes,'check_wu',success)
    with app_for('admin',db) as client:
        assert client.post(PREFIX+'/stations/test-connection',json={'station_id':'IBANDU999'}).status_code==200
        response=client.post(PREFIX+'/stations',json=body)
        assert response.status_code==201,response.text
        assert response.json()['station']['station_id']=='IBANDU999'
        assert 'device_key' not in response.json()
        assert db.rows['IBANDU999']['ingest_token_sha256'] is None
        assert len(calls)==3


def test_require_parameters_before_registration():
    db=FakeRegistry(configured=False)
    with app_for('admin',db) as client:
        r=client.post(PREFIX+'/stations',json={'station_id':'QA-STATION','station_name':'QA','station_type':'piezometer'})
        assert r.status_code==409 and not db.rows


def test_duplicate_json_key_rejected():
    with app_for(None) as client:
        response=client.post(PREFIX+'/observations',content='{"station_id":"A","observed_at":"2026-12-03T15:00:00Z","measurements":{"AA":1,"AA":2}}',headers={'Content-Type':'application/json'})
        assert response.status_code==422


def test_body_size_rejected():
    with app_for(None) as client:
        response=client.post(PREFIX+'/observations',content=' '* (routes.MAX_INGEST_BYTES+1),headers={'Content-Type':'application/json'})
        assert response.status_code==413
