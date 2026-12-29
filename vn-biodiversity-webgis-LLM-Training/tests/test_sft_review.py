import copy
from types import SimpleNamespace
from stac_bot.sft_review import check_row,valid_person
from stac_bot.sft_data import draft,sha_text
from stac_bot.train import validate_sft
import pytest


class FakeTokenizer:
    def encode(self,text):return SimpleNamespace(ids=list(range(len(text.split()))))
    def token_to_id(self,token):return 2


def text_pair():
    text='Alpha one lives in a forest with many rivers and trees.'
    record={'entity_id':'species:1','scientific_name':'Alpha one','source_table':'animal_db_vn','field':'sinh_hoc_sinh_thai','content':text,'content_sha256':sha_text(text),'source_url':'https://example.org/1'}
    from stac_bot.sft_data import text_candidate
    row=text_candidate(record,'train',FakeTokenizer())
    return row,{('species:1','sinh_hoc_sinh_thai'):record}


def test_review_confirms_source_and_rejects_changed_answer():
    row,live=text_pair()
    assert check_row(row,live,{}, {},FakeTokenizer())[0]=='approve'
    bad=copy.deepcopy(row);bad['answer']='An invented claim. [1]'
    assert check_row(bad,live,{}, {},FakeTokenizer())==('reject','answer_not_exact_excerpts')
    live[('species:1','sinh_hoc_sinh_thai')]['content_sha256']='changed'
    assert check_row(row,live,{}, {},FakeTokenizer())==('reject','source_content_changed')


def test_source_verification_does_not_claim_human_review():
    row,_=text_pair();row.update(approved=True,human_reviewed=False,reviewer='',review_method='source_verification',source_verified=True,
                                source_review={'audit_sha256':'a'*64,'example_id':row['example_id']})
    assert validate_sft(row)
    row['source_review']['example_id']='other'
    with pytest.raises(ValueError):validate_sft(row)


def test_source_author_heading_is_not_a_person():
    assert valid_person('Năm công bố')==''
    assert valid_person(None)==''
    assert valid_person('Nguyễn Thiên Tạo')=='Nguyễn Thiên Tạo'


def test_named_comparison_is_not_confused_with_wrong_taxon():
    from stac_bot.sft_data import text_candidate
    text='Giống Alpha two nhưng có kích thước nhỏ hơn và màu lưng khác.'
    record={'entity_id':'species:1','scientific_name':'Alpha one','common_name':'Loài một','source_table':'animal_db_vn','field':'sinh_hoc_sinh_thai','content':text,'content_sha256':sha_text(text),'source_url':'https://example.org/1'}
    row=text_candidate(record,'train',FakeTokenizer());live={('species:1','sinh_hoc_sinh_thai'):record}
    assert check_row(row,live,{}, {},FakeTokenizer(),{'alpha two'})[0]=='approve'
    text='Alpha two là một loài sống ở trong rừng nhiều cây lớn.'
    record.update(content=text,content_sha256=sha_text(text));row=text_candidate(record,'train',FakeTokenizer())
    assert check_row(row,live,{}, {},FakeTokenizer(),{'alpha two'})==('','taxonomic_name_or_subject_requires_review')
