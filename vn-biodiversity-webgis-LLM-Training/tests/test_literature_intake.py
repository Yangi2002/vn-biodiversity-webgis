from stac_bot.literature import explicit_doi, requested_kind
from stac_bot.literature_collect import parse_open_xml
from stac_bot.respond import literature_answer


def test_open_jats_requires_matching_doi_and_explicit_reuse_license():
    import pytest

    xml=b'''<OAI-PMH xmlns="urn:oai"><GetRecord><record><metadata>
    <article><front><article-meta><article-id pub-id-type="doi">10.1234/demo</article-id>
    <permissions><license><license-p>https://creativecommons.org/licenses/by/4.0/</license-p></license></permissions>
    </article-meta></front><body><sec><title>Results</title><p>''' + b'A description of a source sample. '*12 + b'''
    </p></sec></body></article></metadata></record></GetRecord></OAI-PMH>'''
    parsed=parse_open_xml(xml,'10.1234/demo')
    assert parsed['sections'][0]['heading']=='Results'
    assert parsed['license_url']=='https://creativecommons.org/licenses/by/4.0/'
    with pytest.raises(ValueError,match='DOI'):
        parse_open_xml(xml,'10.1234/wrong')
    with pytest.raises(ValueError,match='license'):
        parse_open_xml(xml.replace(b'creativecommons.org',b'example.org'),'10.1234/demo')


def test_metadata_reply_discloses_abstract_gap_for_exact_doi():
    question='Xin abstract của DOI 10.1234/demo?'
    source={'group':'literature','section':'metadata','source_name':'Crossref','title':'A journal article',
            'source_url':'https://doi.org/10.1234/demo','metadata':{'doi':'10.1234/demo','section_kind':'metadata'}}
    answer=literature_answer(question,[source,{**source,'metadata':{'doi':'10.1234/other'}}])
    assert explicit_doi(question)=='10.1234/demo'
    assert requested_kind(question)=='abstract'
    assert len(answer['sources'])==1
    assert 'Kho chưa có abstract' in answer['answer']
