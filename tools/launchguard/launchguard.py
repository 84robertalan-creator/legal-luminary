#!/usr/bin/env python3
"""LaunchGuard: local, non-destructive predeployment review."""
import argparse, ast, datetime, html, http.client, json, os, re, shutil, subprocess, tempfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

SKIP={'.git','node_modules','.venv','venv','__pycache__','dist','build','.next','vendor','coverage'}
EXT={'.py','.js','.jsx','.ts','.tsx','.mjs','.cjs','.html','.css','.json','.yaml','.yml','.toml','.ini','.cfg','.sql','.sh','.tf','.txt','.env','.go','.java','.php','.rb','.rs','.cs','.pem','.key'}
LEVEL={'CRITICAL':0,'HIGH':1,'MEDIUM':2,'LOW':3,'INFO':4}
RULES=[
 ('secret.aws','HIGH','Possible AWS access key',r'\b(?:AKIA|ASIA)[A-Z0-9]{16}\b','Verify and rotate exposed credentials; use a secret manager.'),
 ('secret.github','HIGH','Possible GitHub credential',r'\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})\b','Revoke if real; remove from history and use scoped secrets.'),
 ('secret.privatekey','HIGH','Private key material',r'-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----','Remove keys from source and rotate if exposed.'),
 ('secret.literal','HIGH','Possible hardcoded credential',r"""(?i)\b(?:api[_-]?key|secret[_-]?key|password|client[_-]?secret|access[_-]?token)\s*['"]?\s*[:=]\s*['"][^'"\s]{12,}['"]""",'Validate whether this is a real credential; move real secrets to server-side storage.'),
 ('js.html','MEDIUM','HTML injection review',r'\.innerHTML\s*=|dangerouslySetInnerHTML\s*=|\.outerHTML\s*=','Ensure untrusted content is escaped or sanitized; prefer textContent.'),
 ('js.eval','HIGH','Dynamic code execution review',r'\beval\s*\(|\bnew\s+Function\s*\(','Avoid executing untrusted strings; review data flow.'),
 ('cors.star','MEDIUM','Broad CORS policy review',r"""(?i)(?:Access-Control-Allow-Origin|allow_origins|origin)\s*['"]?\s*[:,=]\s*\[?\s*['"]\*['"]""",'Use an explicit trusted origin allowlist when required.'),
 ('sql.rls','HIGH','Row-level security explicitly disabled',r'(?i)\bdisable\s+row\s+level\s+security\b','Enable RLS and verify tenant-specific policy tests.'),
 ('firebase.open','HIGH','Potential public database rules',r'(?i)allow\s+(?:read|write|read\s*,\s*write|write\s*,\s*read)\s*:\s*if\s+true\b','Restrict rules to authorized users and test them.'),
 ('tls.disabled','HIGH','TLS verification disabled',r'(?i)\b(?:verify|rejectUnauthorized)\s*[:=]\s*(?:False|false)\b','Keep certificate verification enabled.'),
]
def scrub(s):
    s=str(s)
    for _,_,_,r,_ in RULES[:4]: s=re.sub(r,'[REDACTED]',s)
    return s[:350]

def finding(lst,rule,severity,title,path,line,fix,source='Heuristic'):
    lst.append(dict(rule=rule,severity=severity,title=title,path=scrub(path),line=line,fix=fix,source=source))

def scan(root, exclude_dirs=()):
    excludes = set(exclude_dirs)
    out=[]; files=0; skipped=0; manifests=[]
    for base,dirs,names in os.walk(root,followlinks=False):
        dirs[:]=sorted(d for d in dirs if d not in SKIP and not Path(base,d).is_symlink() and Path(base,d).relative_to(root).as_posix() not in excludes)
        for name in sorted(names):
            p=Path(base,name); rel=str(p.relative_to(root))
            if p.is_symlink() or not p.is_file(): skipped+=1;continue
            if p.suffix.lower() not in EXT and not name.startswith('.env') and name not in {'Dockerfile','Gemfile','package-lock.json','yarn.lock','pnpm-lock.yaml','uv.lock','poetry.lock','Pipfile.lock'}: continue
            try:
                if p.stat().st_size>2_000_000 or files>=20000: skipped+=1;continue
                s=p.read_text(encoding='utf-8');files+=1
            except (OSError,UnicodeError): skipped+=1;continue
            if name.startswith('.env') and not name.endswith(('.example','.sample','.template')):
                finding(out,'config.env','MEDIUM','Environment file present',rel,None,'Ensure excluded from Git and deployment artifacts; do not publish real secrets.')
                for i,l in enumerate(s.splitlines(),1):
                    m=re.match(r'^\s*(?:export\s+)?[A-Z0-9_]*(?:SECRET|TOKEN|PASSWORD|API_KEY)[A-Z0-9_]*\s*=\s*(.{12,})$',l,re.I)
                    if m and not any(x in m[1].lower() for x in ('placeholder','example','changeme','dummy','replace_me','your_','${')):
                        finding(out,'secret.env','HIGH','Possible credential in environment file',rel,i,'Verify this value is private and never committed or bundled; rotate if exposed.')
            if name in {'requirements.txt','package.json','pyproject.toml','Gemfile','go.mod','Cargo.toml'}: manifests.append(rel)
            if name=='requirements.txt':
                for i,l in enumerate(s.splitlines(),1):
                    l=l.strip()
                    if l and not l.startswith(('#','-')) and '==' not in l:
                        finding(out,'deps.unpinned','MEDIUM','Dependency version not pinned',rel,i,'Use a reviewed, reproducible lockfile; run a vulnerability scanner.')
            if name=='package.json':
                try:
                    obj=json.loads(s)
                    if (obj.get('dependencies') or obj.get('devDependencies')) and not any((p.parent/n).is_file() for n in ('package-lock.json','yarn.lock','pnpm-lock.yaml','bun.lock','bun.lockb')):
                        finding(out,'deps.lock','MEDIUM','Missing JavaScript package lock',rel,None,'Generate and commit a reviewed lockfile.')
                except (ValueError,TypeError,AttributeError):pass
            if name=='Dockerfile' and not re.search(r'^\s*USER\s+(?!root\b|0\b)\S+',s,re.M|re.I):
                finding(out,'docker.user','MEDIUM','Container non-root user not established',rel,None,'Use a non-root runtime user and least privilege.')
            for rule,sev,title,pattern,fix in RULES:
                if rule.startswith('js.') and p.suffix not in {'.js','.jsx','.ts','.tsx','.mjs','.cjs','.html'}: continue
                if rule=='sql.rls' and p.suffix!='.sql':continue
                for m in re.finditer(pattern,s):
                    token=m.group().lower()
                    if rule.startswith('secret.') and any(x in token for x in ('placeholder','example','your_api','changeme','dummy','replace_me','test_token')):continue
                    finding(out,rule,sev,title,rel,s.count('\n',0,m.start())+1,fix)
            if p.suffix=='.py':
                try:
                    for n in ast.walk(ast.parse(s)):
                        if not isinstance(n,ast.Call):continue
                        fn=ast.unparse(n.func)
                        if fn in ('eval','exec','os.system') or any(k.arg=='shell' and isinstance(k.value,ast.Constant) and k.value.value is True for k in n.keywords):
                            finding(out,'py.execution','HIGH','Risky Python execution review',rel,n.lineno,'Avoid shell or dynamic code execution; use argument lists.')
                        if fn in ('pickle.loads','pickle.load','yaml.unsafe_load'):
                            finding(out,'py.deserialize','HIGH','Unsafe deserialization review',rel,n.lineno,'Do not deserialize untrusted input with unsafe loaders.')
                except (SyntaxError,RecursionError):skipped+=1
    return out,files,skipped,[scrub(x) for x in manifests]

def web_headers(url,findings):
    u=urlsplit(url)
    if u.scheme!='http' or u.hostname not in ('127.0.0.1','localhost','::1') or u.username or u.password or u.fragment:
        raise ValueError('Only explicit loopback HTTP URLs are accepted.')
    c=http.client.HTTPConnection('127.0.0.1' if u.hostname=='localhost' else u.hostname,u.port or 80,timeout=5)
    try:
        c.request('GET',u.path or '/')
        r=c.getresponse(); hdr={k.lower():v for k,v in r.getheaders()}; status=r.status
    finally:c.close()
    required={'content-security-policy':'Set an appropriate Content-Security-Policy.','x-content-type-options':'Set X-Content-Type-Options: nosniff.','referrer-policy':'Set a restrictive Referrer-Policy.','x-frame-options':'Use CSP frame-ancestors or X-Frame-Options.'}
    for key,fix in required.items():
        if key=='x-frame-options' and 'frame-ancestors' in hdr.get('content-security-policy',''):continue
        if key not in hdr: finding(findings,'http.'+key,'MEDIUM','Missing '+key,'Loopback homepage',None,fix,'Runtime')
    return {'status':status,'scope':'One local GET; header presence only, no penetration test'}

def engine_checks(root,out,requested,allow_network):
    # Explicit opt-in; no automatic installation. No raw tool logs are persisted.
    engines=[
      ('gitleaks',['gitleaks','dir','.','--redact=100','--report-format=json','--no-banner','--exit-code=1'],False),
      ('semgrep',['semgrep','scan','--config=auto','--metrics=off','--json','.'],True),
      ('osv-scanner',['osv-scanner','scan','source','-r','--format=json','.'],True),
      ('trivy',['trivy','fs','--format=json','--scanners','vuln,misconfig','.'],True)]
    result=[]
    for name,cmd,network in engines:
        item={'name':name,'status':'NOT RUN','detail':'Not requested'}
        if requested:
            if not shutil.which(name):item['detail']='Executable not installed'
            elif network and not allow_network:item['detail']='Network-enabled engine needs --allow-network'
            else:
                try:
                    with tempfile.TemporaryDirectory(prefix='launchguard-engine-') as tmp:
                        report=Path(tmp)/'gitleaks.json'
                        actual=cmd+['--report-path',str(report)] if name=='gitleaks' else cmd
                        p=subprocess.run(actual,cwd=root,stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=300,env={k:v for k,v in os.environ.items() if k in ('PATH','HOME','USER','TMPDIR','LANG','SYSTEMROOT','SSL_CERT_FILE','SSL_CERT_DIR')})
                        # Do not treat exit code alone as a clean result.
                        data=json.loads(report.read_text() if name=='gitleaks' else p.stdout)
                    if p.returncode not in (0,1):raise ValueError('Engine reported an error')
                    issues=[]
                    if name=='gitleaks':issues=[('HIGH','Possible exposed secret') for _ in (data or [])] if isinstance(data,list) or data is None else None
                    elif name=='semgrep':
                        if 'results' not in data or data.get('errors'):raise ValueError('Engine reported incomplete results')
                        issues=[({'ERROR':'HIGH','WARNING':'MEDIUM','INFO':'LOW'}.get(x.get('extra',{}).get('severity'),'MEDIUM'),'SAST finding: review in engine') for x in data['results']]
                    elif name=='osv-scanner':
                        if 'results' not in data:raise ValueError('Unsupported result format')
                        issues=[('HIGH','Known dependency vulnerability: triage severity') for r in data['results'] for pkg in r.get('packages',[]) for _ in pkg.get('vulnerabilities',[])]
                    else:
                        if 'Results' not in data:raise ValueError('Unsupported result format')
                        issues=[(x.get('Severity','MEDIUM') if x.get('Severity') in LEVEL else 'MEDIUM','Vulnerability or misconfiguration: review in engine') for r in (data.get('Results') or []) for x in (r.get('Vulnerabilities') or [])+(r.get('Misconfigurations') or [])]
                    if issues is None:raise ValueError('Unsupported result format')
                    for sev,title in issues:finding(out,'engine.'+name,sev,title,'See engine for location',None,'Re-run the engine for details; resolve or triage findings.',name)
                    item.update(status='COMPLETED',detail=f'{len(issues)} findings; review native engine output separately')
                except (OSError,ValueError,TypeError,AttributeError,KeyError,subprocess.TimeoutExpired):item.update(status='ERROR',detail='Engine unavailable, timed out, or output incomplete; do not treat as passed')
        result.append(item)
    return result

def review(root,url=None,engines=False,allow_network=False,exclude_dirs=()):
    out,files,skipped,manifests=scan(root,exclude_dirs)
    runtime=web_headers(url,out) if url else None
    e=engine_checks(root,out,engines,allow_network)
    return {'name':root.name,'date':datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'),'files':files,'skipped':skipped,'excluded_dirs':list(exclude_dirs),'manifests':manifests,'runtime':runtime,'engines':e,'findings':out,'verification':[],'limitations':['Heuristic matches require human triage; no guarantee of safety.','Git history, full data flow, application authorization, mobile binaries, cloud settings and active attack testing are not covered by built-in checks.','Common dependency and generated-output directories are excluded; file size limit 2 MB and 20,000 eligible files. Skipped count does not include excluded directories or non-source files.','CVE results are unknown unless a vulnerability engine completes.']}

def finalize(d):
    d['findings'].sort(key=lambda x:(LEVEL[x['severity']],x['path'],x['line'] or 0))
    d['counts']={x:sum(f['severity']==x for f in d['findings']) for x in LEVEL}
    d['gate']='BLOCKED — resolve or triage high-risk findings' if d['counts']['CRITICAL']+d['counts']['HIGH'] else 'REVIEW REQUIRED — automated checks cannot approve deployment'
    return d

def save(d,out):
    finalize(d);out.mkdir(parents=True,exist_ok=True)
    (out/'report.json').write_text(json.dumps(d,indent=2,ensure_ascii=False)+'\n')
    esc=lambda x:html.escape(str(x),quote=True)
    rows=''.join('<tr><td><span class="'+esc(f['severity'])+'">'+esc(f['severity'])+'</span></td><td><strong>'+esc(f['title'])+'</strong><small>'+esc(f['source'])+' · '+esc(f['rule'])+'</small></td><td><code>'+esc(f['path'])+((':'+str(f['line'])) if f['line'] else '')+'</code></td><td>'+esc(f['fix'])+'</td></tr>' for f in d['findings'])
    counts=''.join('<div><small>'+esc(k)+'</small><b>'+str(v)+'</b></div>' for k,v in d['counts'].items())
    engines=''.join('<li><strong>'+esc(x['name'])+'</strong> — '+esc(x['status'])+' · '+esc(x['detail'])+'</li>' for x in d['engines'])
    verify=''.join('<li><strong>'+esc(x['status'])+'</strong> · '+esc(x['check'])+' — '+esc(x['observed'])+'</li>' for x in d['verification'])
    limits=''.join('<li>'+esc(x)+'</li>' for x in d['limitations'])
    page="""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"><title>LaunchGuard security review</title><style>
    *{box-sizing:border-box}body{margin:0;background:#10141b;color:#e3e9f2;font:15px/1.55 system-ui,sans-serif}main{max-width:1100px;margin:auto;padding:36px 22px 65px}header{border-bottom:1px solid #293444;padding-bottom:24px}h1{font-size:38px;margin:4px 0}h2{font-size:22px;margin-top:32px}small{display:block;color:#96a5b8}p,li{color:#c0cddd}ul{padding-left:24px}li{margin:8px 0}.gate{padding:16px;margin:20px 0;background:#382824;border:1px solid #ad695c;border-radius:7px;color:#ffd8c6;font-weight:700}.counts{display:grid;grid-template-columns:repeat(auto-fit,minmax(95px,1fr));gap:9px}.counts div{padding:15px;background:#1a2230;border-radius:6px}.counts b{font-size:31px}.scroll{overflow:auto}table{border-collapse:collapse;width:100%;min-width:660px}th,td{padding:14px 10px;text-align:left;border-bottom:1px solid #293444;vertical-align:top}th{background:#1d2734;color:#b6c3d6}td code{overflow-wrap:anywhere;color:#aabfea}td small{margin-top:4px}.HIGH,.CRITICAL{color:#ff9b8b;font-weight:700}.MEDIUM{color:#f4c679;font-weight:700}.LOW,.INFO{color:#a7c9e6;font-weight:600}footer{margin-top:40px;border-top:1px solid #293444;padding-top:18px;color:#96a5b8}
    </style><main><header><small>LAUNCHGUARD / PRE-DEPLOYMENT REVIEW</small><h1>"""+esc(d['name'])+"""</h1><small>"""+esc(d['date'])+""" · """+str(d['files'])+""" text files examined · """+str(d['skipped'])+""" skipped (eligible files)</small></header><div class="gate">"""+esc(d['gate'])+"""</div><div class="counts">"""+counts+"""</div><h2>Findings &amp; remediation</h2><div class="scroll"><table><thead><tr><th>Priority</th><th>Finding</th><th>Location</th><th>Recommended action</th></tr></thead><tbody>"""+(rows or '<tr><td colspan="4">No matches in the executed checks. Manual review is still required.</td></tr>')+"""</tbody></table></div><h2>Project-specific verification</h2><ul>"""+(verify or '<li>No project-specific verification provided.</li>')+"""</ul><h2>External engines</h2><ul>"""+engines+"""</ul><h2>Scope &amp; limitations</h2><ul>"""+limits+"""</ul><footer>Local review only · No deployment approval or certification</footer></main></html>"""
    (out/'report.html').write_text(page)
    return 2 if d['counts']['HIGH']+d['counts']['CRITICAL'] else 1

def relative_dir(value):
    if not value or "\\" in value:
        raise argparse.ArgumentTypeError("Use a relative POSIX directory path.")
    candidate=PurePosixPath(value)
    if candidate.is_absolute() or candidate == PurePosixPath(".") or ".." in candidate.parts:
        raise argparse.ArgumentTypeError("Use a relative POSIX directory path.")
    return candidate.as_posix()

def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('project',type=Path);ap.add_argument('--out',type=Path,required=True);ap.add_argument('--loopback-url');ap.add_argument('--engines',action='store_true');ap.add_argument('--allow-network',action='store_true');ap.add_argument('--exclude-dir',action='append',default=[],type=relative_dir,help='Exclude an exact relative directory from built-in checks (repeatable).');ap.add_argument('--ci',action='store_true',help='Return 0 only for a completed nonempty heuristic scan with no high/critical findings. Manual review remains required.');a=ap.parse_args()
    root=a.project.resolve();out=a.out.resolve()
    if not root.is_dir() or out==root or root in out.parents:ap.error('Project must be a directory and report output must be outside it.')
    try:d=review(root,a.loopback_url,a.engines,a.allow_network,a.exclude_dir);code=save(d,out)
    except (OSError,ValueError) as e:ap.error(str(e))
    print(d['gate']);print(d['counts']);print('Reports:',out)
    if a.ci:
        if d['files'] == 0:
            print('CI blocked: no eligible files were read.')
            return 2
        if any(e['status']!='COMPLETED' for e in d['engines']) and a.engines:
            print('CI blocked: requested external engines did not all complete.')
            return 2
        return 0 if code == 1 else code
    return code
if __name__=='__main__':raise SystemExit(main())
