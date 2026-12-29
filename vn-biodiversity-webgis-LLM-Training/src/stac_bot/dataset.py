"""Prepare reproducible language data; never treat raw DB labels as approved QA."""
from collections import defaultdict,Counter
from pathlib import Path
import hashlib
import json
import os
import shutil
import tempfile


def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()


def build(output):
    """Materialize user-requested training snapshot with cross-split duplicates excluded."""
    from .corpus import stream_corpus

    output=Path(output).resolve()
    if output.exists():raise FileExistsError('Output exists; choose a new dataset directory')
    output.parent.mkdir(parents=True,exist_ok=True)
    rows=list(stream_corpus())
    roles=defaultdict(set)
    for row in rows:roles[row['content_sha256']].add(row['partition'])
    conflicts={k for k,v in roles.items() if len(v)>1}
    counts=Counter(); seen=set()
    with tempfile.TemporaryDirectory(prefix='.stac-data-',dir=output.parent) as tmp:
        root=Path(tmp);handles={part:(root/(part+'.jsonl')).open('x',encoding='utf-8',newline='\n') for part in ('train','validation','test')}
        try:
            for row in rows:
                if row['content_sha256'] in conflicts:counts['cross_split_duplicates_excluded']+=1;continue
                key=(row['partition'],row['content_sha256'])
                if key in seen:counts['within_split_duplicates_excluded']+=1;continue
                seen.add(key);handles[row['partition']].write(json.dumps(row,ensure_ascii=False)+'\n');counts[row['partition']]+=1
        finally:
            for f in handles.values():f.close()
        if not all(counts[p] for p in ('train','validation','test')):
            raise ValueError('Each partition needs at least one document')
        meta={'kind':'stac-language-corpus-v1','counts':dict(counts),
              'files_sha256':{p+'.jsonl':sha(root/(p+'.jsonl')) for p in ('train','validation','test')},
              'scope':'selected species, Red List, protected-area and explicitly licensed open literature; local holdout; no generated QA',
              'limitations':['scientific synonyms and near-duplicate leakage require further review','source license and correctness not established']}
        (root/'manifest.json').write_text(json.dumps(meta,ensure_ascii=False,indent=2),encoding='utf-8')
        os.replace(root,output)
    return meta
