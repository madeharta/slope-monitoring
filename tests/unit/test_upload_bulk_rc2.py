import asyncio, hashlib, importlib.util, tempfile, unittest, zipfile
from pathlib import Path
from datetime import date,timedelta
from unittest.mock import patch
p=Path(__file__).resolve().parents[2]/'apps/api/routers/v1/upload_bulk.py'
spec=importlib.util.spec_from_file_location('bulk',p); b=importlib.util.module_from_spec(spec); spec.loader.exec_module(b)
def row(name,data): return dict(file_name=name,byte_length=len(data),sha256=hashlib.sha256(data).hexdigest())
class Conn:
    def __init__(self,data): self.data=data; self.calls=[]
    async def fetch(self,sql,names):
        self.calls.append(names); return [dict(file_name=n,payload=self.data[n]) for n in names if n in self.data]
class Test(unittest.TestCase):
    def test_dates(self):
        lo,hi=b.bounds(date(2025,1,1),date(2026,12,5)); self.assertEqual(lo.utcoffset(),timedelta(hours=7)); self.assertEqual(hi.day,6)
        with self.assertRaises(ValueError): b.bounds(date(2026,1,2),date(2026,1,1))
    def test_archive_over_32m(self):
        data={f'{i}.csv':bytes([i])* (9*2**20) for i in range(4)}
        entries,size,token=b.manifest([row(n,d) for n,d in data.items()]); self.assertGreater(size,32*2**20)
        c=Conn(data)
        with tempfile.TemporaryFile() as out,patch.object(b,'check_disk'):
            asyncio.run(b.build_archive(c,entries,size,out)); self.assertEqual(len(c.calls),4)
            self.assertEqual(out.seek(0,2),size); out.seek(0)
            with zipfile.ZipFile(out) as z:
                self.assertIsNone(z.testzip()); self.assertEqual([z.read(e[1]) for e in entries],list(data.values()))
    def test_corrupt_missing(self):
        e,s,_=b.manifest([row('x.csv',b'abc')]);
        for data in ({},{'x.csv':b'abd'}):
            with tempfile.TemporaryFile() as out,patch.object(b,'check_disk'),self.assertRaises(ValueError): asyncio.run(b.build_archive(Conn(data),e,s,out))
    def test_limits(self):
        for rows in ([],[dict(row('a.csv',b''),byte_length=b.MAX_SINGLE+1)]):
            with self.assertRaises(ValueError): b.manifest(rows)
        with patch.object(b,'MAX_BYTES',30),self.assertRaises(ValueError): b.manifest([row('a.csv',b'x')])
        with patch.object(b,'MAX_FILES',1),self.assertRaises(ValueError): b.manifest([row('a.csv',b'x'),row('b.csv',b'x')])
    def test_disk_reserve(self):
        with patch.object(b.shutil,'disk_usage',return_value=type('D',(),{'free':b.RESERVE})()),self.assertRaises(ValueError): b.check_disk(1)
    def test_names_fingerprint(self):
        e,s,t=b.manifest([row('../a.csv',b'a'),row('a.csv',b'a')]); self.assertEqual(len({x[1] for x in e}),2); self.assertTrue(all('/' not in x[1] for x in e)); self.assertNotEqual(t,b.manifest([row('../a.csv',b'b'),row('a.csv',b'a')])[2])
if __name__=='__main__': unittest.main(verbosity=2)
