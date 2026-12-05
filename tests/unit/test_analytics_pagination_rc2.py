import ast, asyncio, unittest, importlib.util
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
P=Path(__file__).resolve().parents[2]
repo=P/'services/monitoring_service/sensor_read_repository.py'
spec=importlib.util.spec_from_file_location('repo',repo);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
class Context:
 def __init__(self,value):self.value=value
 async def __aenter__(self):return self.value
 async def __aexit__(self,*args):pass
class Conn:
 def __init__(self):self.calls=[]
 def acquire(self):return Context(self)
 def transaction(self,**kw):self.calls.append(('transaction',kw));return Context(self)
 async def fetch(self,q,*args):self.calls.append((q,args));return []
 async def fetchval(self,q,*args):self.calls.append((q,args));return 20000
class Tests(unittest.IsolatedAsyncioTestCase):
 async def test_catalog_sql(self):
  c=Conn();t=datetime(2026,12,4,tzinfo=timezone.utc);r=module.SensorReadRepository(c)
  await r.list_accel_events_page(site_id='S',device_id='R',from_time=t,to_time=t,after=(t,7),limit=200)
  q,args=c.calls[-1];self.assertIn('e.event_end >= $3',q);self.assertIn('e.event_start <= $4',q);self.assertIn('(e.event_start, e.event_id) < ($5, $6)',q);self.assertIn('ORDER BY e.event_start DESC, e.event_id DESC',q);self.assertEqual(args,('S','R',t,t,t,7,201))
 async def test_wave_sql(self):
  c=Conn();t=datetime(2026,12,4,tzinfo=timezone.utc);r=module.SensorReadRepository(c)
  total,rows=await r.get_accel_waveform_page(file_name='x',device_id='R',after=(t,4999),limit=5000)
  self.assertEqual(total,20000);self.assertEqual(c.calls[0],('transaction',{'isolation':'repeatable_read','readonly':True}));q,args=c.calls[-1];self.assertIn('(time, sample_index) > ($3, $4)',q);self.assertEqual(args,('x','R',t,4999,5001));self.assertIn('ORDER BY time, sample_index',q)
 def test_cursor(self):
  # Isolate actual helpers, no application startup or external dependencies.
  import sys,types
  fake=types.ModuleType('fastapi')
  class HTTPException(Exception):
   def __init__(self,status_code,detail):self.status_code=status_code
  fake.HTTPException=HTTPException; prior=sys.modules.get('fastapi');sys.modules['fastapi']=fake
  try:
   tree=ast.parse((P/'apps/api/routers/v1/sensors.py').read_text());ns={'datetime':datetime};nodes=[x for x in tree.body if isinstance(x,ast.FunctionDef) and x.name in ('_iso','_page_cursor','_read_page_cursor')];exec(compile(ast.Module(body=nodes,type_ignores=[]),'cursor','exec'),ns)
   t=datetime(2026,12,4,0,0,0,123456,tzinfo=timezone.utc);scope=['waveform','x','R'];token=ns['_page_cursor'](scope,{'time':t,'sample_index':4999},'time','sample_index');self.assertEqual(ns['_read_page_cursor'](token,scope),(t,4999))
   for invalid,sc in [(token,['waveform','x','other']),('!',scope)]:
    with self.assertRaises(HTTPException):ns['_read_page_cursor'](invalid,sc)
  finally:
   if prior is None:sys.modules.pop('fastapi',None)
   else:sys.modules['fastapi']=prior
if __name__=='__main__':unittest.main(verbosity=2)
