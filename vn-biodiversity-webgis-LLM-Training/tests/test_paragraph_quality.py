import copy
from types import SimpleNamespace
import pytest
from stac_bot.cleaning import strip_noise,field_text,conservation_sources,physical_issue
from stac_bot.quality import EarlyStop,SFTPolicy,generation_metrics,paragraph_quality
from stac_bot.paragraph_data import paragraph_candidate


def test_cleaning_preserves_rare_extremes_and_missing_values():
    assert strip_noise('Loài sống ở độ cao 4200 m. Tin mới cập nhật quảng cáo')=='Loài sống ở độ cao 4200 m.'
    assert field_text('Mai mềm. Sinh học, sinh thái Sống ở sông.','dac_diem_nhan_dang')=='Mai mềm.'
    assert physical_issue('ndvi',-0.3) is None
    assert physical_issue('ndvi',1.4)=='index_outside_physical_range'
    assert physical_issue('precipitation',2000,'mm') is None
    assert physical_issue('precipitation',None,'mm') is None


def test_term_dictionary_url_cannot_substantiate_species_assessment():
    labels=[{'category':'EN','criteria':'Ti','source_field':'vnredlist_raw_text','source_url':'https://other.org'},
            {'category':'EN','criteria':'','source_field':'phan_hang','source_url':'https://other.org'}]
    accepted,rejected=conservation_sources(labels,[{'field':'phan_hang','content':'EN A2cd.','source_url':'https://selected.org'}],[])
    assert len(rejected)==1 and rejected[0]['reason']=='malformed_criteria'
    assert len(accepted)==1 and accepted[0]['source_url']=='https://selected.org'


def test_targets_have_real_paragraphs_and_traceable_source_facts():
    tok=SimpleNamespace(encode=lambda s:SimpleNamespace(ids=s.split()))
    common={'entity_id':'animal:1','common_name':'Ba ba gai','scientific_name':'Palea steindachneri','source_url':'https://example.org/turtle','partition':'train'}
    records=[{**common,'field':'dac_diem_nhan_dang','content':'Loài rùa mai mềm cỡ lớn. Mai dài tới 430 mm.'},
             {**common,'field':'sinh_hoc_sinh_thai','content':'Loài sống ở sông, suối. Thức ăn là động vật thủy sinh.'}]
    row=paragraph_candidate(records,tok)
    assert len(row['answer'].split('\n\n'))==3 and 'Palea steindachneri' in row['answer']
    assert row['evidence'][1]['content'] in records[0]['content']
    assert row['human_reviewed'] is False and row['reviewer']==''


def baseline():return {'macro_answer_token_f1':.2,'exact_by_case':[True,False],
    'invalid_or_missing_citations':1,'repeated':1,'answers_with_unsupported_numbers':1,
    'refusal_accuracy':1.0,'paragraph_completion_rate':.5}


def test_patience_survives_resume_and_counts_evaluations():
    base=baseline();m=EarlyStop(base,patience=2)
    assert not m.observe(base,250)['stop']
    resumed=EarlyStop(base,patience=2,state=copy.deepcopy(m.state))
    assert resumed.observe(base,500)['stop']


def test_f1_gain_cannot_lose_old_successes_or_add_unsupported_numbers():
    base=baseline();new={**base,'macro_answer_token_f1':.8,'exact_by_case':[False,True]}
    assert not EarlyStop(base).observe(new,250)['improved']
    new.update(exact_by_case=[True,True],answers_with_unsupported_numbers=2)
    assert not EarlyStop(base).observe(new,250)['improved']
    new['answers_with_unsupported_numbers']=0
    assert EarlyStop(base).observe(new,250)['improved']


def test_metric_tracks_paragraphs_and_catches_invented_numbers():
    row={'kind':'paragraph_description','answer':'Mai dài 430 mm. [1]\n\nSống ở sông. [1]',
         'question':'Mô tả loài','evidence':[{'number':1,'content':'Mai dài 430 mm. Sống ở sông.'}]}
    metrics=generation_metrics(['Mai dài 999 mm. [1]'],[row])
    assert metrics['answers_with_unsupported_numbers']==1 and metrics['paragraph_completion_rate']==0
    assert metrics['refusal_accuracy'] is None


def test_invalid_policy_cannot_disable_patience():
    with pytest.raises(ValueError):SFTPolicy(patience=0)


def test_paragraph_gate_requires_correct_identity_complete_cited_facts_and_clean_structure():
    tok=SimpleNamespace(encode=lambda s:SimpleNamespace(ids=s.split()))
    common={'entity_id':'animal:1','common_name':'Ba ba gai','scientific_name':'Palea steindachneri',
            'source_url':'https://example.org/turtle','partition':'validation'}
    row=paragraph_candidate([
        {**common,'field':'dac_diem_nhan_dang','content':'Loài rùa mai mềm cỡ lớn. Mai dài tới 430 mm.'},
        {**common,'field':'sinh_hoc_sinh_thai','content':'Loài sống ở sông, suối. Thức ăn là động vật thủy sinh.'},
    ],tok)
    answer=row['answer']
    assert paragraph_quality(answer,row)['passed']
    assert 'missing_scientific_name' in paragraph_quality(answer.replace('Palea steindachneri','Palea other'),row)['reasons']
    assert 'incomplete_source_coverage' in paragraph_quality(answer.replace(' Mai dài tới 430 mm.',''),row)['reasons']
    assert 'excessive_blank_lines' in paragraph_quality(answer.replace('\n\n','\n'*20),row)['reasons']
    assert 'repeated_text' in paragraph_quality(answer+'\n\n'+answer.split('\n\n')[-1],row)['reasons']
    assert not paragraph_quality(answer.replace('[2]','[3]'),row)['passed']
    assert not paragraph_quality(answer+'\n\nỞ đó [3]',row)['passed']
