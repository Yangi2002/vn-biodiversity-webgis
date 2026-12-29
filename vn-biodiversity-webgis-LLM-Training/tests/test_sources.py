import httpx
import pytest
from stac_bot.sources import lookup


def test_provider_request_is_explicit_and_carries_provenance():
    def fake(request):
        assert request.url.host=='api.gbif.org'
        assert request.url.params['name']=='Neofelis nebulosa'
        return httpx.Response(200,json={'scientificName':'Neofelis nebulosa'})
    with httpx.Client(transport=httpx.MockTransport(fake)) as client:
        out=lookup('gbif','Neofelis nebulosa',client=client)
    assert out['source']=='gbif' and out['data']['scientificName']=='Neofelis nebulosa'
    with pytest.raises(ValueError):lookup('untrusted','name')


def test_red_list_token_stays_in_header_not_returned_url(monkeypatch):
    monkeypatch.setenv('IUCN_API_TOKEN','test-secret')
    def fake(request):
        assert request.url.host=='api.iucnredlist.org'
        assert request.headers['Authorization']=='Bearer test-secret'
        assert request.url.path=='/api/v4/taxa/scientific_name'
        assert request.url.params['genus_name']=='Neofelis'
        assert request.url.params['species_name']=='nebulosa'
        return httpx.Response(200,json={'result':[]})
    with httpx.Client(transport=httpx.MockTransport(fake)) as client:
        out=lookup('iucn','Neofelis nebulosa',client=client)
    assert 'test-secret' not in str(out)


def test_rejects_untrusted_configured_provider_host(monkeypatch):
    monkeypatch.setenv('GBIF_API_URL','https://example.com/v1')
    with pytest.raises(ValueError,match='official HTTPS host'):
        lookup('gbif','Neofelis nebulosa')
