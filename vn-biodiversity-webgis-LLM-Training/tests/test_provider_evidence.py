from stac_bot.provider_evidence import provider_documents,deduplicate,gbif_taxon_document,inaturalist_taxon_document


def test_gbif_uses_canonical_name_but_keeps_authorship():
    data={'canonicalName':'Palea steindachneri','scientificName':'Palea steindachneri (Siebenrock, 1906)',
          'matchType':'EXACT','usageKey':2442749}
    hit=gbif_taxon_document('Palea steindachneri',data,'species:a')
    assert hit['source_url']=='https://www.gbif.org/species/2442749'
    assert 'Siebenrock, 1906' in hit['content']
    assert gbif_taxon_document('Palea steindachneri',{**data,'matchType':'FUZZY'},'species:a') is None
    assert gbif_taxon_document('Amyda ornata',data,'species:a') is None


def test_inaturalist_canonical_url_from_taxon_id():
    hit=inaturalist_taxon_document('Mallotus barbatus',{'name':'Mallotus barbatus','id':628134},'species:b')
    assert hit['source_url']=='https://www.inaturalist.org/taxa/628134'
    assert inaturalist_taxon_document('Mallotus barbatus',{'name':'Mallotus barbatus','id':True},'species:b') is None


def test_literature_requires_exact_species_mention_and_carries_no_habitat_claim():
    response={'data':{'resultList':{'result':[
        {'id':'1','source':'MED','title':'Neofelis nebulosa in a forest','doi':'10.1234/X','pubYear':'2020'},
        {'id':'2','source':'MED','title':'Neofelis diardi in a forest','doi':'10.1234/Y'}]}}}
    docs=provider_documents('europepmc','Neofelis nebulosa',response,'species:one')
    assert len(docs)==1 and docs[0]['entity_id']=='species:one'
    assert docs[0]['source_url']=='https://doi.org/10.1234/x'
    assert 'không tự chứng minh' in docs[0]['content']


def test_iucn_name_and_geographic_scope_are_preserved():
    data={'data':{'assessments':[
        {'taxon_scientific_name':'Neofelis nebulosa','assessment_id':12,'url':'https://www.iucnredlist.org/species/1/12','red_list_category_code':'VU','latest':True,'year_published':'2021','scopes':[{'description':{'en':'Global'}}]},
        {'taxon_scientific_name':'Neofelis diardi','assessment_id':13,'url':'https://www.iucnredlist.org/species/2/13','red_list_category_code':'EN'}]}}
    docs=provider_documents('iucn','Neofelis nebulosa',data,'species:one')
    assert len(docs)==1 and 'Global' in docs[0]['content'] and 'VU' in docs[0]['content']


def test_duplicate_doi_merges_provenance_only_within_same_species():
    a={'document_id':'a','entity_id':'species:one','source_name':'europepmc','source_url':'https://doi.org/10.1234/ABC','doi':'10.1234/ABC','content':'one','group':'literature'}
    b={**a,'document_id':'b','source_name':'crossref','doi':'10.1234/abc'}
    c={**b,'document_id':'c','entity_id':'species:two'}
    result=deduplicate([a,b,c])
    assert len(result)==2 and len(result[0]['provenance'])==2
    assert result[1]['entity_id']=='species:two'
