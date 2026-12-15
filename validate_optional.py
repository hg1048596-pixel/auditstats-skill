"""Optional development checks; no internet, no official input or answer files."""
import sys, json, csv, math, sqlite3, os, time, shutil
from pathlib import Path
import tempfile
import numpy as np
from scipy import stats
import statsmodels.stats.oneway as ow
from statsmodels.stats.multitest import multipletests
from statsmodels.api import OLS,add_constant
from sklearn.datasets import load_iris,load_wine,load_diabetes
from estimates import analyze,holm
from run import run
from evidence import save,writecsv
from check import verify,parse,close
sandbox=tempfile.TemporaryDirectory()
root=Path(sandbox.name)
os.environ.setdefault('MPLCONFIGDIR',str(root/'.mplcache'))
rng=np.random.default_rng(321)
t0=time.perf_counter()
for i in range(50):
    arrays=[rng.normal(j,1+j,rng.integers(5,50)) for j in range(3)]
    data=[dict(y=y,group=str(j),record=k,used=True) for j,a in enumerate(arrays) for k,y in enumerate(a)]
    p=dict(method='welch_anova',seed=10,alpha=.05,B=200)
    r={}
    analyze(data,p,r)
    o=r['omnibus']; ref=ow.anova_oneway(arrays,use_var='unequal')
    close(o['F'],ref.statistic);close(o['df2'],ref.df_denom);close(o['p'],ref.pvalue)
    for c in r['contrasts']:
        a,b=[arrays[int(c[k])] for k in ('first','second')]
        ref=stats.ttest_ind(a,b,equal_var=False)
        close(c['t'],ref.statistic);close(c['p'],ref.pvalue);close(c['df'],ref.df)
        np.testing.assert_allclose(c['ci'],ref.confidence_interval())
    ps=rng.random(9)
    np.testing.assert_allclose(holm(ps),multipletests(ps,method='holm')[1])
print('PASS 50 random designs: Welch ANOVA, 150 Welch pairs, 50 Holm families')
for name,get,method in [('iris',load_iris,'welch_anova'),('wine',load_wine,'kruskal'),('diabetes',load_diabetes,'ols')]:
    d=get()
    path=root/name
    path.mkdir()
    rows=[(str(i).zfill(4),float(x[0]),int(y)) for i,(x,y) in enumerate(zip(d.data,d.target))]
    header=['id','measurement','label']
    writecsv(path/'input.csv',header,rows)
    with sqlite3.connect(path/'data.db') as db:
        db.execute('create table samples(id text,measurement real,label integer)')
        db.executemany('insert into samples values (?,?,?)',rows[::-1])
    p=dict(case_id='local-'+name,source='input.csv',y='measurement',unit='raw scale',method=method,
           duplicates='retain',key=['id'],basis='local sklearn integration check only',
           compare=dict(path='data.db',table='samples',numeric=['measurement','label']))
    if method=='ols':
        p.update(y='label',x='measurement',x_unit='scaled')
    else:p.update(group='label')
    save(path/'plan.json',p)
    r=run(path/'plan.json',path/'out')
    verify(path/'out')
    assert r['comparison']['equal_on_projection'] and r['flow']['included']==len(rows)
    if method=='ols':
        fit=OLS(d.target,add_constant(d.data[:,0])).fit()
        close(r['association']['slope'],fit.params[1])
        np.testing.assert_allclose(r['association']['slope_ci'],fit.conf_int()[1])
    if method=='welch_anova':
        a=ow.anova_oneway(d.data[:,0],groups=d.target,use_var='unequal')
        close(a.statistic,r['omnibus']['F'])
    if method=='kruskal':
        vals=d.data[:,0]
        ranks=stats.rankdata(vals)
        h=(12/(len(vals)*(len(vals)+1))*sum(ranks[d.target==j].sum()**2/(d.target==j).sum() for j in np.unique(d.target))-3*(len(vals)+1))/stats.tiecorrect(ranks)
        close(h,r['omnibus']['H'])
    with sqlite3.connect(path/'data.db') as db:
        for label,n,avg in db.execute('select label,count(*),avg(measurement) from samples group by label'):
            if method!='ols':
                cell=r['by_group'][str(label)]
                close(cell['mean'],avg);assert cell['n']==n
    print(name,'passed',len(rows))
    if name=='iris':
        r2=run(path/'out/plan.json',path/'replay')
        assert parse(path/'out/stats.json')['omnibus']==parse(path/'replay/stats.json')['omnibus']
print('PASS time',time.perf_counter()-t0)


sandbox.cleanup()
