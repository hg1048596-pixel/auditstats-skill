"""Bind a case-specific JSON template to actual evidence. No expressions or shell."""
from pathlib import Path
import sys, os, tempfile
from check import parse,contract,require,verify
from evidence import save,sha

def assemble(case_file,template_file,dest):
    dest=Path(dest).resolve()
    root=dest.parent
    case=parse(case_file)
    template=parse(template_file)
    refs=[]
    cache={}
    def bind(obj,at):
        if isinstance(obj,list): return [bind(v,at+'/'+str(i)) for i,v in enumerate(obj)]
        if not isinstance(obj,dict): return obj
        if set(obj)=={'$from'}:
            ref=obj['$from']
            name,sep,ptr=ref.partition('#')
            require(sep and (not ptr or ptr.startswith('/')),'Use file.json#/key/index')
            path=(root/name).resolve()
            require(root in path.parents and path!=dest and not Path(name).is_absolute(),'Expected relative evidence path in output')
            if path not in cache:
                if path.name in ('stats.json','profile.json','sensitivity.json','plan.json'):
                    verify(path.parent)
                    manifest=parse(path.parent/'sha256.json')
                    require(path.name in manifest,'Untracked evidence '+name)
                    owner=parse(path.parent/'stats.json')
                    require(owner.get('case_id')==case['case_id'],'Wrong case in '+name)
                    require(owner.get('status') in ('computed','review'),'Use explicit partial handling for '+name)
                cache[path]=(parse(path),sha(path))
            value,digest=cache[path]
            for token in ptr.split('/')[1:]:
                token=token.replace('~1','/').replace('~0','~')
                if isinstance(value,list):
                    require(token.isdecimal(),'List index must be non-negative')
                    value=value[int(token)]
                elif isinstance(value,dict): value=value[token]
                else: raise ValueError('Pointer beyond leaf '+ref)
            refs.append(dict(target=at,source=ref,sha256=digest))
            return value
        return {k:bind(v,at+'/'+k.replace('~','~0').replace('/','~1')) for k,v in obj.items()}
    result=bind(template,'')
    require(isinstance(result,dict),'Expected top-level object')
    result.setdefault('case_id',case['case_id'])
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        f=Path(tmp)/'candidate.json'
        save(f,result)
        contract(case_file,f)
        save(root/(dest.stem+'.sources.json'),dict(case_sha256=sha(case_file),template_sha256=sha(template_file),bindings=refs))
        os.replace(f,dest)
    print('Wrote',dest,'| bound fields:',len(refs))

if __name__=='__main__':
    if len(sys.argv)!=4: raise SystemExit('assemble.py CASE.json TEMPLATE.json RESULT.json')
    assemble(*sys.argv[1:])

