"""HTTP -> HTTPS only for XASS. No filesystem reads, application, database or credentials."""
import re

DOMAINS = (b'redvps.site', b'www.redvps.site')
VHOSTS = {domain+suffix: domain for domain in DOMAINS for suffix in (b'',b':80')}
UNSAFE = re.compile(rb'[\x00-\x20\x7f-\xff\\#]')

def redirect(scope):
    hosts=[v.lower() for k,v in scope['headers'] if k.lower()==b'host']
    if len(hosts)!=1 or hosts[0] not in VHOSTS:
        return 421, []
    if scope['method'] not in ('GET','HEAD'):
        return 405, [(b'allow',b'GET, HEAD')]
    path=scope.get('raw_path',b'')
    query=scope.get('query_string',b'')
    if not path.startswith(b'/') or path.startswith(b'//') or b'?' in path or UNSAFE.search(path+query):
        return 400, []
    if len(path)+len(query)>8192:
        return 414, []
    target=b'https://'+VHOSTS[hosts[0]]+path+(b'?'+query if query else b'')
    return 307, [(b'location',target)]

async def app(scope,receive,send):
    code,headers=redirect(scope)
    headers.extend([(b'content-length',b'0'),(b'cache-control',b'no-store'),(b'referrer-policy',b'no-referrer')])
    await send({'type':'http.response.start','status':code,'headers':headers})
    await send({'type':'http.response.body','body':b''})

def run():
    import uvicorn
    uvicorn.run(app,host='0.0.0.0',port=8080,lifespan='off',loop='asyncio',http='h11',ws='none',
                proxy_headers=False,access_log=False,server_header=False,log_config=None,
                log_level='critical',timeout_keep_alive=4,limit_concurrency=24)
