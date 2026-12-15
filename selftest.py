"""Run with python -B selftest.py. Uses synthetic data only."""
from pathlib import Path
import math, tempfile, sqlite3
from evidence import read,clean,reconcile,save
from run import run,validate
from assemble import assemble
import numpy as np
from estimates import md
from check import verify,close,parse,require
from estimates import holm,analyze

def test(root):
    sample=Path(__file__).resolve().parent/'example'
    r=run(sample/'plan.json',root/'demo')
    verify(root/'demo')
    assemble(sample/'case.json',sample/'template.json',root/'result.json')
    assembled=parse(root/'result.json')
    require(assembled['effective_n']==12,'wrong effective n')
    close(assembled['estimate']['contrast']['mean_diff'],3)
    c=r['contrasts'][0]
    require(r['flow']['included']==12,'expected 12 records')
    close(c['mean_diff'],3)
    close(c['se'],math.sqrt(7/6))
    close(c['df'],10)
    close(c['ci'][0],.5933349767047971)
    close(c['p'],.019535605462663155)
    require(holm([.03,.008,.6])==[.06,.024,.6],'Holm failed')
    fields,rows,_=read(sample/'measure.csv')
    dbfile=root/'test.sqlite'
    spec={'table':'demo','numeric':['value']}
    with sqlite3.connect(dbfile) as db:
        db.execute('CREATE TABLE demo(specimen TEXT,arm TEXT,value REAL)')
        db.executemany('INSERT INTO demo VALUES(?,?,?)',[tuple(row.values()) for row in rows[::-1]])
        db.commit()
        require(reconcile(fields,rows,dbfile,spec,{''})['equal_on_projection'],'Order should not matter')
        db.execute("UPDATE demo SET specimen='changed' WHERE specimen='b02'")
        db.commit()
        m=reconcile(fields,rows,dbfile,spec,{''})
        require(not m['equal_on_projection'] and m['source_only_records']==[8],'Missed equal-count change')
    p=parse(sample/'plan.json')
    conflict=clean(fields,rows+[dict(rows[0],value='777')],p)
    require(not any(e['used'] for e,row in zip(conflict,rows+[rows[0]]) if row['specimen']=='a01'),'Key conflict leaked')
    p=dict(y='v',group='g',pair='id',levels=['after','before'],method='paired',duplicates='retain',alpha=.05)
    pairs=[dict(id=str(i),g=g,v=str(y)) for i,(x,z) in enumerate([(1,3),(2,6),(3,9)]) for g,y in [('before',x),('after',z)]]
    pairs.append(dict(id='unmatched',g='before',v='9'))
    data=clean(['id','g','v'],pairs,p)
    require(not data[-1]['used'],'unmatched observation leaked')
    res={}
    analyze(data,p,res)
    close(res['contrasts'][0]['t'],math.sqrt(12))
    close(res['contrasts'][0]['mean_diff'],4)
    try: md(np.array([.1]*3),np.zeros(3),'paired',.05,1)
    except ValueError: pass
    else: raise AssertionError('Constant paired differences accepted')
    plan=parse(root/'demo'/'plan.json')
    for bad in [dict(levels='AB'),dict(contrasts=['AB']),dict(method='paired',pair='specimen',contrasts=[['A','B']])]:
        try: validate({**plan,**bad})
        except ValueError: pass
        else: raise AssertionError('Accepted malformed or contradictory plan')
    invalid=clean(fields,[dict(rows[0],value='1_3')],plan)
    require('invalid_y' in invalid[0]['reasons'],'Invalid decimal accepted')
    incomplete=[dict(e) for e in data]
    for e in incomplete:
        if e['group']=='before': e['used']=False
    res={}
    try: analyze(incomplete,dict(method='anova',alpha=.05),res)
    except ValueError: pass
    else: raise AssertionError('Empty group lost')
    require(res['by_group']['before']['n']==0,'Missing group disappeared')
    before=parse(root/'result.json')
    r=parse(root/'demo'/'stats.json')
    r['flow']['included']=999
    save(root/'demo'/'stats.json',r)
    try: assemble(sample/'case.json',sample/'template.json',root/'result.json')
    except ValueError as err: require('Changed artifact' in str(err),'Wrong failure')
    else: raise AssertionError('Changed stats accepted')
    require(parse(root/'result.json')==before,'Replaced good result with a failed one')
    print('PASS synthetic reference, Holm, SQLite, conflict quarantine and paired alignment')

if __name__=='__main__':
    with tempfile.TemporaryDirectory() as d: test(Path(d))

