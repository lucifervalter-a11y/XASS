"""Regression tests for the XASS-only HTTP upgrade helper."""
import unittest
import httpx
from deploy.synology import site_redirect as s

class Upgrade(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client=httpx.AsyncClient(base_url='http://redvps.site',transport=httpx.ASGITransport(app=s.app))

    async def asyncTearDown(self):
        await self.client.aclose()

    async def test_only_two_names(self):
        for host in ('redvps.site','www.redvps.site','REDVPS.site:80'):
            for method in ('GET','HEAD'):
                r=await self.client.request(method,'/projects/?from=profile%2Ftop&n=2',headers={'Host':host})
                self.assertEqual((r.status_code,r.content),(307,b''))
                name=host.split(':')[0].lower()
                self.assertEqual(r.headers['location'],'https://'+name+'/projects/?from=profile%2Ftop&n=2')
                self.assertNotIn('set-cookie',r.headers)
                self.assertEqual(r.headers['cache-control'],'no-store')

    async def test_no_other_service(self):
        for host in ('play.redvps.site','example.net','nas-test.synology.me','redvps.site:5001'):
            r=await self.client.get('/',headers={'Host':host})
            self.assertEqual(r.status_code,421)
            self.assertNotIn('location',r.headers)
        self.assertEqual((await self.client.post('/')).status_code,405)

    def test_domain_and_raw_path(self):
        scope=dict(headers=[(b'host',b'redvps.site')],method='GET',raw_path=b'/projects/')
        for path in (b'',b'//other.test',b'/\r\n',b'/\\',b'/#x',b'http://other.test',b'/'*8200):
            self.assertEqual(s.redirect(dict(scope,raw_path=path)),(400,[]))
        self.assertEqual(s.redirect(dict(scope,query_string=b'a'*8200)),(414,[]))
        self.assertEqual(s.redirect(dict(scope,headers=[])),(421,[]))
        self.assertEqual(s.redirect(dict(scope,headers=scope['headers']*2)),(421,[]))
        self.assertEqual(s.redirect(dict(scope,query_string=b't\r\n')),(400,[]))
