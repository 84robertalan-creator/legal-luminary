import json, tempfile, unittest, threading, subprocess, sys
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from launchguard import scan, review, save, web_headers, finalize, main

class Tests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.base=Path(self.temp.name);self.root=self.base/'project';self.root.mkdir()
    def tearDown(self):self.temp.cleanup()
    def put(self,n,v):
        p=self.root/n;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(v)
    def test_secret_redacted(self):
        fake='ghp_'+'A'*36
        self.put('src.js','const key="'+fake+'";')
        d=review(self.root);out=self.base/'out'
        self.assertEqual(save(d,out),2)
        self.assertEqual(d['counts']['HIGH'],1)
        for f in out.iterdir():self.assertNotIn(fake,f.read_text())
    def test_env(self):
        self.put('.env','PRIVATE_TOKEN='+'Z'*18)
        self.put('.env.example','PRIVATE_TOKEN=replace_me_here')
        f=scan(self.root)[0]
        self.assertEqual(sum(x['rule']=='secret.env' for x in f),1)
        self.assertEqual(sum(x['rule']=='config.env' for x in f),1)
    def test_python_and_ui(self):
        self.put('app.py','import subprocess\nsubprocess.run("test", shell=True)')
        self.put('assets/app.js','el.innerHTML = value;')
        self.assertEqual({x['rule'] for x in scan(self.root)[0]},{'js.html','py.execution'})
    def test_dependencies(self):
        self.put('package.json','{"dependencies":{"x":"^1"}}')
        self.put('requirements.txt','Pillow>=10.0\n')
        self.assertEqual({x['rule'] for x in scan(self.root)[0]},{'deps.lock','deps.unpinned'})
    def test_database(self):
        self.put('migration.sql','alter table demo disable row level security;')
        self.put('rules.txt','allow read, write: if true;')
        self.assertEqual({x['rule'] for x in scan(self.root)[0]},{'sql.rls','firebase.open'})
    def test_exclusions(self):
        self.put('node_modules/x.js','eval(input)')
        outside=self.base/'outside.js';outside.write_text('eval(input)')
        (self.root/'symlink.js').symlink_to(outside)
        f,files,skipped,_=scan(self.root);self.assertEqual(f,[]);self.assertEqual(files,0);self.assertEqual(skipped,1)
    def test_no_findings_is_not_pass(self):
        self.put('safe.py','print("example")')
        d=finalize(review(self.root));self.assertTrue(d['gate'].startswith('REVIEW REQUIRED'));self.assertTrue(all(x['status']=='NOT RUN' for x in d['engines']))
    def test_report_html_escaping(self):
        self.put('<script>.py','eval("x")')
        out=self.base/'out';save(review(self.root),out)
        self.assertIn('&lt;script&gt;.py',(out/'report.html').read_text())
        self.assertNotIn('<script>.py',(out/'report.html').read_text())
    def test_non_loopback_rejected(self):
        for url in ['http://example.com/','https://127.0.0.1/','http://user@127.0.0.1/']:
            with self.assertRaises(ValueError):web_headers(url,[])
    def test_exact_directory_exclusion(self):
        self.put('tools/launchguard/example.js','eval(value)')
        self.put('app/example.js','eval(value)')
        findings,files,_,_=scan(self.root,['tools/launchguard'])
        self.assertEqual(files,1)
        self.assertEqual([f['path'] for f in findings],['app/example.js'])
    def test_ci_exit_codes(self):
        script=Path(__file__).with_name('launchguard.py')
        args=[sys.executable,str(script),str(self.root),'--out',str(self.base/'report'),'--ci']
        self.assertEqual(subprocess.run(args,capture_output=True).returncode,2)
        self.put('safe.py','print("example")')
        self.assertEqual(subprocess.run(args,capture_output=True).returncode,0)
        self.put('risky.js','eval(input)')
        self.assertEqual(subprocess.run(args,capture_output=True).returncode,2)
    def test_local_headers(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200);self.send_header('Content-Security-Policy',"frame-ancestors 'none'");self.end_headers()
            def log_message(self,*a): pass
        srv=HTTPServer(('127.0.0.1',0),Handler);t=threading.Thread(target=srv.serve_forever);t.start()
        try:
            f=[];self.assertEqual(web_headers(f'http://127.0.0.1:{srv.server_port}/',f)['status'],200)
            self.assertEqual({x['rule'] for x in f},{'http.x-content-type-options','http.referrer-policy'})
        finally:srv.shutdown();t.join();srv.server_close()

if __name__=='__main__':unittest.main()
