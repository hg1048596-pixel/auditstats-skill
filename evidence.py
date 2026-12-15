"""Local source inventory, row provenance, and SQLite reconciliation. Python 3.9+."""
from pathlib import Path
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from contextlib import closing
import re, csv, hashlib, json, math, sqlite3, sys, shutil

DECIMAL=re.compile(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?')

def number(value):
    text=str(value).strip()
    if not DECIMAL.fullmatch(text): raise ValueError('Expected decimal number')
    v=float(text)
    if not math.isfinite(v) or (v==0 and Decimal(text)!=0): raise ValueError('Out of range')
    return v

def save(file, value):
    temp = file.with_suffix(file.suffix+'.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)+'\n', encoding='utf8')
    temp.replace(file)

def load(path):
    return Path(path).read_text(encoding='utf-8-sig')

def sha(path):
    h=hashlib.sha256()
    with open(path,'rb') as stream:
        for block in iter(lambda:stream.read(1024*1024), b''):
            h.update(block)
    return h.hexdigest()

def writecsv(file, header, rows):
    with open(file,'w',encoding='utf8',newline='') as f:
        w=csv.writer(f)
        w.writerow(header)
        w.writerows(rows)

def dbopen(path):
    conn=sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True)
    conn.execute('PRAGMA query_only=ON')
    conn.execute('PRAGMA trusted_schema=OFF')
    return closing(conn)

def quote(s):
    return '"'+s.replace('"','""')+'"'

def schema(path):
    with dbopen(path) as db:
        tables={}
        for name,sql in db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"):
            tables[name]=dict(ddl=sql,columns=list(db.execute('PRAGMA table_info('+quote(name)+')')),
                              rows=db.execute('SELECT COUNT(*) FROM '+quote(name)).fetchone()[0])
        return tables

def read(path,table=None,delimiter=None,encoding='utf-8-sig'):
    if table:
        sql='SELECT * FROM '+quote(table)
        with dbopen(path) as db:
            cur=db.execute(sql)
            fields=[x[0] for x in cur.description]
            rows=cur.fetchall()
    else:
        sql=None
        with open(path,encoding=encoding,newline='') as f:
            r=csv.reader(f,delimiter=delimiter or ('\t' if path.suffix.lower()=='.tsv' else ','),strict=True)
            fields=next(r,[])
            rows=list(r)
    if not fields or len(fields)!=len(set(fields)) or any(not k.strip() for k in fields):
        raise ValueError('Missing, empty or duplicate column names')
    for i,row in enumerate(rows,1):
        if len(row)!=len(fields):
            raise ValueError(f'width mismatch at record {i}')
    return fields,[dict(zip(fields,r)) for r in rows],sql

def profile(fields,rows,missing):
    result={}
    for k in fields:
        vals=[str(row[k]) for row in rows if row[k] is not None and str(row[k]).strip() not in missing]
        nums=[]
        for x in vals:
            try:
                nums.append(number(x))
            except ValueError: pass
        result[k]=dict(missing=len(rows)-len(vals),distinct=len(set(vals)),finite_numeric=len(nums),
                       minimum=min(nums,default=None),maximum=max(nums,default=None),top=Counter(vals).most_common(5))
    return dict(n=len(rows),excess_full_duplicates=len(rows)-len({tuple(r.values()) for r in rows}),columns=result)

def inventory(root):
    result={}
    for path in sorted(root.rglob('*')):
        if not path.is_file() or path.is_symlink(): continue
        item=result[str(path.relative_to(root))]=dict(bytes=path.stat().st_size,sha256=sha(path))
        try:
            with open(path,'rb') as f: magic=f.read(16)
            if magic==b'SQLite format 3\x00' or path.suffix.lower() in ('.sqlite','.sqlite3','.db'):
                item['tables']=schema(path)
            elif path.suffix.lower() in ('.csv','.tsv'):
                fields,rows,_=read(path)
                item['profile']=profile(fields,rows,{''})
            elif path.name=='case.json':
                obj=json.loads(load(path))
                item.update(keys=list(obj),case_id=obj.get('case_id'),contract=obj.get('output_contract'))
        except Exception as e:
            item['inspection_error']=str(e)
    return result

def snapshot(src,out,name):
    src=Path(src).resolve()
    if not src.is_file(): raise FileNotFoundError(str(src))
    for suffix in ('-wal','-journal'):
        side=Path(str(src)+suffix)
        if side.exists() and side.stat().st_size: raise ValueError('Need consistent SQLite backup before snapshot')
    dest=out/(name+src.suffix)
    shutil.copyfile(src,dest)
    if sha(src)!=sha(dest): raise ValueError('source changed during copy')
    return dest

def reconcile(fields,rows,dbfile,spec,missing):
    cols,other,sql=read(dbfile,spec['table'])
    mapping=spec.get('map',{k:k for k in fields})
    if not mapping or not set(mapping)<=set(fields) or not set(mapping.values())<=set(cols) or len(set(mapping.values()))!=len(mapping):
        raise ValueError('Supply a one-to-one source -> DB column map')
    numeric=set(spec.get('numeric',[]))
    if not numeric<=set(mapping): raise ValueError('numeric must be mapped source fields')
    def norm(k,x):
        if x is None or str(x).strip()=='': return ('missing','')
        if k in numeric and DECIMAL.fullmatch(str(x).strip()):
            try:
                v=Decimal(str(x))
                if v.is_finite(): return ('number',v)
            except InvalidOperation: pass
        return ('text',str(x))
    def index(data,isdb):
        ret=defaultdict(list)
        for i,r in enumerate(data,1):
            ret[tuple(norm(k,r[v if isdb else k]) for k,v in mapping.items())].append(i)
        return ret
    a,b=index(rows,False),index(other,True)
    def excess(x,y):
        return sorted(i for key,ids in x.items() for i in ids[len(y.get(key,[])):])
    left,right=excess(a,b),excess(b,a)
    return dict(sql=sql,table=spec['table'],schema=schema(dbfile),map=mapping,numeric=sorted(numeric),
                source_n=len(rows),db_n=len(other),source_only_records=left,db_only_records=right,
                equal_on_projection=not(left or right),full_projection=len(mapping)==len(fields)==len(cols),
                db_only_examples=[other[i-1] for i in right[:10]],source_only_examples=[rows[i-1] for i in left[:10]],
                locator='1-based data record in snapshot / returned query order; duplicate matches interchangeable')

def clean(fields,rows,p):
    y,g=p['y'],p.get('group')
    key=p.get('key',[])
    uc=p.get('unit_column')
    required=set(key+[x for x in (y,g,uc,p.get('pair'),p.get('x')) if x])
    if not required<=set(fields): raise ValueError('Unknown columns: '+str(required-set(fields)))
    if p['duplicates'] not in ['retain','collapse']: raise ValueError('choose retain or collapse')
    missing=set(p.get('missing',[]))|{''}
    def absent(v): return v is None or str(v).strip() in missing
    num=number
    keys=defaultdict(set)
    for r in rows:
        if key and not any(absent(r[k]) for k in key):
            keys[tuple(r[k] for k in key)].add(tuple(r.values()))
    seen={}
    log=[]
    for i,r in enumerate(rows,1):
        raw=tuple(r.values())
        first=seen.setdefault(raw,i)
        reasons=[]
        if first!=i and p['duplicates']=='collapse': reasons.append('full_duplicate')
        if any(absent(r[k]) for k in key): reasons.append('missing_key')
        elif key and len(keys[tuple(r[k] for k in key)])>1: reasons.append('conflicting_key')
        group=str(r[g]) if g else 'all'
        if g and absent(r[g]): reasons.append('missing_group')
        elif 'levels' in p and group not in p['levels']: reasons.append('outside_levels')
        pair=str(r[p['pair']]) if p.get('pair') else None
        if p.get('pair') and absent(r[p['pair']]): reasons.append('missing_pair')
        factor=1.0
        if uc:
            if absent(r[uc]) or str(r[uc]) not in p['factors']:
                reasons.append('unknown_unit')
                factor=None
            else:
                factor=num(p['factors'][str(r[uc])])
                if factor<=0: raise ValueError('Invalid scale')
        vals={}
        for label,k in [('y',y),('x',p.get('x'))]:
            if not k: continue
            vals[label]=None
            if absent(r[k]): reasons.append('missing_'+label)
            else:
                try:
                    scale=factor if label=='y' else 1
                    if scale is not None: vals[label]=num(num(r[k])*scale)
                except (ValueError,TypeError,OverflowError): reasons.append('invalid_'+label)
        log.append(dict(record=i,group=group,pair=pair,**vals,factor=factor,duplicate_of=first if first!=i else None,
                        reasons=reasons,flag_iqr=False,used=not reasons))
    if p.get('pair'):
        cells=Counter((e['pair'],e['group']) for e in log if e['used'])
        for e in log:
            if not e['used']: continue
            counts=[cells[e['pair'],level] for level in p['levels']]
            if max(counts)>1 or min(counts)==0:
                e['reasons'].append('ambiguous_pair' if max(counts)>1 else 'incomplete_pair')
                e['used']=False
    return log

if __name__=='__main__':
    root=Path(sys.argv[1])
    if not root.is_dir(): raise SystemExit('Expected input directory')
    save(Path(sys.argv[2]),inventory(root))

