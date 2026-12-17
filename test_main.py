import os, tempfile, unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
import httpx
import main

class Access(unittest.TestCase):
    def test_team(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ,DB=d+"/test.db"):
            import importlib
            importlib.reload(main)
            with main.closing(main.db()) as c:
                main.add(c,main.Login(name='admin',password='test-password'),1)
            a,b=[TestClient(main.app,headers={"X-Team":"1"}) for _ in range(2)]
            def account(name): return dict(name=name,password="test-password")
            self.assertEqual(a.get('/api/state').status_code,401)
            a.post('/api/login',json=account('admin')).raise_for_status()
            a.post('/api/users',json=account('worker')).raise_for_status()
            b.post('/api/login',json=account('worker')).raise_for_status()
            self.assertEqual(b.post('/api/users',json=account('wrong')).status_code,403)
            for uid in (1,2):
                a.post('/api/tasks',json=dict(uid=uid,title='task',due='2027-01-01')).raise_for_status()
            self.assertEqual(len(b.get('/api/state').json()['tasks']),1)
            self.assertEqual(b.post('/api/tasks/1/true').status_code,404)
            b.post('/api/tasks/2/true').raise_for_status()
            for provider,key,data in [('OpenAI','OPENAI',{'choices':[{'message':{'content':'ok'}}]}),('Claude','ANTHROPIC',{'content':[{'type':'text','text':'ok'}]})]:
                with patch.dict(os.environ,{key+'_API_KEY':'test',key+'_MODEL':'test'}),patch.object(main.httpx,'post',return_value=httpx.Response(200,json=data,request=httpx.Request('POST','https://example.org'))):
                    main.ask(main.Prompt(provider=provider,text='hi'),type('Req',(),{'cookies':b.cookies})())
            self.assertEqual(len(b.get('/api/state').json()['history']),2)
            self.assertEqual(a.get('/api/state').json()['history'],[])
            b.post('/api/logout')
            self.assertEqual(b.get('/api/state').status_code,401)
