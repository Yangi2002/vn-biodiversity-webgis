"""Explicit scientific source catalog; API requests never happen on import."""
import httpx
import os
import re
from urllib.parse import urlsplit

SOURCES = {
    'gbif': ('GBIF_API_URL','https://api.gbif.org/v1','api.gbif.org','/species/match'),
    'inaturalist': ('INATURALIST_API_URL','https://api.inaturalist.org/v1','api.inaturalist.org','/taxa'),
    'europepmc': ('EUROPEPMC_API_URL','https://www.ebi.ac.uk/europepmc/webservices/rest','www.ebi.ac.uk','/search'),
    'crossref': ('CROSSREF_API_URL','https://api.crossref.org','api.crossref.org','/works'),
    'iucn': ('IUCN_API_URL','https://api.iucnredlist.org/api/v4','api.iucnredlist.org','/taxa/scientific_name'),
}


def configured_providers():
    if 'STAC_API_FALLBACK_SOURCES' in os.environ:
        requested={item.strip().casefold() for item in os.environ['STAC_API_FALLBACK_SOURCES'].split(',')}
    else:
        requested={name for name, (setting,*_) in SOURCES.items() if os.getenv(setting)}
    return tuple(name for name in SOURCES if name in requested and
                 (name!='iucn' or bool(os.getenv('IUCN_API_TOKEN'))))


def wants_literature(question):
    return bool(re.search(r'bài báo|nghiên cứu|công bố khoa học|tài liệu khoa học|\bdoi\b|\b10\.\d{4,9}/|'
                          r'europe\s*pmc|crossref|\babstract\b|toàn văn|full[ -]?text',question,re.I))


def fallback_providers(question,bundle):
    available=set(configured_providers())
    explicit={'gbif':r'\bgbif\b','inaturalist':r'\binaturalist\b','iucn':r'\biucn\b',
              'europepmc':r'europe\s*pmc','crossref':r'\bcrossref\b'}
    providers=[name for name,pattern in explicit.items() if name in available and re.search(pattern,question,re.I)]
    if providers:
        return providers
    if wants_literature(question):
        if any(doc.get('source_name') in ('Europe PMC','Crossref','PubMed Central') for doc in bundle['documents']):
            return []
        return [name for name in ('europepmc','crossref') if name in available]
    if not (bundle.get('species') or {}).get('evidence'):
        return [name for name in ('gbif','inaturalist') if name in available]
    return []


def lookup(source, name, *, client=None):
    """Return provider data separately from local evidence, with provenance."""
    if source not in SOURCES or not isinstance(name,str) or not name.strip() or len(name)>200:
        raise ValueError('Unknown source or invalid query')
    key,default,host,suffix=SOURCES[source]
    base=os.getenv(key,default).rstrip('/')
    parsed=urlsplit(base)
    if parsed.scheme!='https' or parsed.hostname!=host or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('Source URL must use the expected official HTTPS host')
    params = {'gbif':{'name':name},'inaturalist':{'q':name,'per_page':5},
              'europepmc':{'query':'"'+name.strip()+'"','format':'json','resultType':'core','pageSize':5},
              'crossref':{'query.bibliographic':name,'rows':5},'iucn':{}}[source]
    headers={}
    if source=='iucn':
        parts=name.strip().split()
        if len(parts) not in (2,3) or not all(p.isalpha() for p in parts):
            raise ValueError('IUCN lookup needs an unambiguous binomial or trinomial scientific name')
        params={'genus_name':parts[0],'species_name':parts[1]}
        if len(parts)==3:params['infra_name']=parts[2]
        token=os.getenv('IUCN_API_TOKEN')
        if not token:raise ValueError('IUCN_API_TOKEN is required for IUCN Red List')
        headers['Authorization']='Bearer '+token
    url=base+suffix
    own = client is None
    client = client or httpx.Client(timeout=15.0,follow_redirects=False)
    try:
        response=client.get(url,params=params,headers=headers)
        response.raise_for_status()
        return {'source':source,'request_url':str(response.request.url),'data':response.json()}
    finally:
        if own:client.close()
