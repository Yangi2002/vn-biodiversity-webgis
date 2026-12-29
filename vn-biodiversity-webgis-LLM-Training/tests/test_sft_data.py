import csv,json
from pathlib import Path
import pytest
from tokenizers import Tokenizer,models,pre_tokenizers
from stac_bot import sft_data
from stac_bot.dataset import sha
from stac_bot.labels import candidate


def fixture_inputs(tmp_path):
    corpus=tmp_path/'corpus';corpus.mkdir();labels=tmp_path/'labels';labels.mkdir();gee=tmp_path/'gee';gee.mkdir()
    tok=Tokenizer(models.WordLevel({'<pad>':0,'<unk>':1,'<eos>':2},unk_token='<unk>'));tok.pre_tokenizer=pre_tokenizers.Whitespace()
    token=tmp_path/'tokenizer.json';tok.save(str(token))
    for part,name in zip(sft_data.PARTS,('Alpha one','Beta two','Gamma three')):
        text=f'{name} lives in a forest with rivers and trees.'
        row={'entity_id':name,'scientific_name':name,'source_table':'animal_db_vn','field':'sinh_hoc_sinh_thai','content':text,'content_sha256':sft_data.sha_text(text),'source_url':'https://example.org/'+part}
        (corpus/(part+'.jsonl')).write_text(json.dumps(row)+'\n',encoding='utf-8')
        label=candidate(part,name,'VU',None,2024,'https://example.org/redlist/'+part)
        (labels/(part+'.jsonl')).write_text(json.dumps(label)+'\n',encoding='utf-8')
        (gee/part).mkdir();(gee/part/'qa.jsonl').write_text('',encoding='utf-8')
    manifest={'kind':'stac-language-corpus-v1','files_sha256':{p+'.jsonl':sha(corpus/(p+'.jsonl')) for p in sft_data.PARTS}}
    (corpus/'manifest.json').write_text(json.dumps(manifest),encoding='utf-8')
    return corpus,labels,gee,token


def test_build_and_finalize_require_explicit_review_and_resume_hashes(tmp_path,monkeypatch):
    from stac_bot import qa_audit
    monkeypatch.setattr(qa_audit,'audit_directory',lambda path:{'issues':{},'scientific_name_cross_partition_overlap':0})
    monkeypatch.setattr(sft_data,'gee_candidates',lambda path:iter([]))
    inputs=fixture_inputs(tmp_path);out=tmp_path/'candidates'
    result=sft_data.build(*inputs,out)
    assert result['manifest']['counts']=={'train':3,'validation':3,'test':3}
    assert result['manifest']['training_ready'] is False
    assert sft_data.build(*inputs,out,resume=True)['status']=='resumed_verified'
    with pytest.raises(ValueError,match='Approve'):
        sft_data.finalize(out,inputs[-1],tmp_path/'ready')
    with (out/'review.csv').open(encoding='utf-8-sig',newline='') as f:
        reader=csv.DictReader(f);fields=reader.fieldnames;decisions=list(reader)
    for r in decisions:r.update(decision='approve',reviewer='fixture reviewer')
    with (out/'review.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader();writer.writerows(decisions)
    final=sft_data.finalize(out,inputs[-1],tmp_path/'ready')
    assert final['manifest']['counts']['train']==3
    assert (tmp_path/'ready'/'refusal-train.jsonl').is_file()
    assert sft_data.finalize(out,inputs[-1],tmp_path/'ready',resume=True)['status']=='resumed_verified'
    (out/'train.jsonl').write_text('{}\n')
    with pytest.raises(ValueError,match='changed'):sft_data.verify(out)


def test_spatial_roles_reject_cross_partition_region(tmp_path):
    for part in sft_data.PARTS:
        (tmp_path/part).mkdir()
        (tmp_path/part/'qa.jsonl').write_text(json.dumps({'region_key':'same','spatial_group':'same'})+'\n')
    with pytest.raises(ValueError,match='crosses'):sft_data.spatial_roles(tmp_path)


def test_text_does_not_invent_or_cut_an_answer(tmp_path):
    *_,token=fixture_inputs(tmp_path);tok=Tokenizer.from_file(str(token))
    text='A source sentence without terminal punctuation'
    record={'field':'sinh_hoc_sinh_thai','content':text,'content_sha256':sft_data.sha_text(text),'source_url':'https://example.org/a'}
    assert sft_data.text_candidate(record,'train',tok) is None


def test_multisource_pairs_only_same_subject_and_keeps_citations(tmp_path,monkeypatch):
    from stac_bot import qa_audit
    monkeypatch.setattr(qa_audit,'audit_directory',lambda path:{'issues':{},'scientific_name_cross_partition_overlap':0})
    monkeypatch.setattr(sft_data,'gee_candidates',lambda path:iter([]))
    corpus,labels,gee,token=fixture_inputs(tmp_path)
    original=json.loads((corpus/'train.jsonl').read_text())
    text='Alpha one is recorded in mountains and valleys in Vietnam.'
    extra={**original,'field':'phan_bo','content':text,'content_sha256':sft_data.sha_text(text)}
    with (corpus/'train.jsonl').open('a',encoding='utf-8') as f:f.write(json.dumps(extra)+'\n')
    manifest=json.loads((corpus/'manifest.json').read_text());manifest['files_sha256']['train.jsonl']=sha(corpus/'train.jsonl')
    (corpus/'manifest.json').write_text(json.dumps(manifest))
    out=tmp_path/'out';sft_data.build(corpus,labels,gee,token,out)
    pair=next(r for r in sft_data.rows(out/'train.jsonl') if r['kind']=='multi_source')
    assert pair is not None and '[1]' in pair['answer'] and '[2]' in pair['answer']
    assert {e['source_entity_id'] for e in pair['evidence']}=={'Alpha one'}
    assert pair['approved'] is False


def test_finalize_source_review_keeps_author_separate_from_reviewer(tmp_path,monkeypatch):
    from stac_bot import qa_audit
    monkeypatch.setattr(qa_audit,'audit_directory',lambda path:{'issues':{},'scientific_name_cross_partition_overlap':0})
    monkeypatch.setattr(sft_data,'gee_candidates',lambda path:iter([]))
    inputs=fixture_inputs(tmp_path);out=tmp_path/'candidates';sft_data.build(*inputs,out)
    with (out/'review.csv').open(encoding='utf-8-sig',newline='') as f:
        reader=csv.DictReader(f);fields=reader.fieldnames+['review_method'];decisions=list(reader)
    audit=[]
    for p in sft_data.PARTS:
        for row in sft_data.rows(out/(p+'.jsonl')):
            audit.append({'example_id':row['example_id'],'decision':'approve','candidate_sha256':sft_data.key(row),
                          'source_attribution':{'source_author':'Source author'},'reason':'fixture_verified'})
    for r in decisions:r.update(decision='approve',reviewer='',review_method='source_verification')
    with (out/'review.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(decisions)
    sft_data.write_jsonl(out/'source-review.jsonl',audit)
    receipt={'candidate_manifest_sha256':sha(out/'manifest.json'),'review_sha256':sha(out/'review.csv'),'audit_sha256':sha(out/'source-review.jsonl')}
    (out/'source-review.json').write_text(json.dumps(receipt))
    sft_data.finalize(out,inputs[-1],tmp_path/'ready')
    first=next(sft_data.rows(tmp_path/'ready'/'train.jsonl'))
    assert first['reviewer']=='' and first['human_reviewed'] is False
    assert first['source_attribution']['source_author']=='Source author'
