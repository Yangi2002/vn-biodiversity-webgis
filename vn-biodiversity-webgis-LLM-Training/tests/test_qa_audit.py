import copy
from stac_bot.qa_audit import audit_rows
from stac_bot.corpus import entity_partition
from stac_bot.labels import candidate


def test_label_audit_finds_stale_source_without_approving():
    record=['1','Neofelis nebulosa','VU','A2',2024,'https://example.org/1']
    row=candidate(*record);part=entity_partition('vnredlist_profiles','1',record[1])
    result=audit_rows({part:[row]}, {'1':record})
    assert not result['issues'] and result['training_ready'] is False
    bad=copy.deepcopy(row);bad['answer']='Phân hạng trong hồ sơ: EX. [1]'
    result=audit_rows({part:[bad]}, {'1':record})
    assert result['issues']['candidate_differs_from_current_source']==1


def test_label_audit_flags_wrong_split_and_missing_record():
    record=['1','Neofelis nebulosa','VU',None,2024,'https://example.org/1']
    row=candidate(*record);expected=entity_partition('vnredlist_profiles','1',record[1])
    wrong=next(p for p in ('train','validation','test') if p!=expected)
    result=audit_rows({wrong:[row]}, {'1':record})
    assert result['issues']['partition_differs_from_policy']==1
    assert audit_rows({wrong:[row]}, {})['issues']['source_record_missing']==1
