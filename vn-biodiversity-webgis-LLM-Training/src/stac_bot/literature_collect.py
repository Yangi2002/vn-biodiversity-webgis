"""Stage verified journal DOIs from the live audit, without writing PostgreSQL."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from urllib.parse import quote
import xml.etree.ElementTree as ET

import httpx

from .corpus import clean_narrative
from .dataset import sha
from .provider_evidence import doi_key
from .sft_run import save

EUROPE_PMC = 'https://www.ebi.ac.uk/europepmc/webservices/rest'
PMC_OAI = 'https://pmc.ncbi.nlm.nih.gov/api/oai/v1/mh/'
CROSSREF = 'https://api.crossref.org/works'
OPEN_LICENSE = re.compile(r'https?://creativecommons\.org/(?:licenses/by(?:-nc)?(?:-sa|-nd)?/[0-9.]+|publicdomain/zero/[0-9.]+)/?', re.I)
XML_MAX_BYTES = 8_000_000


def journal_kind(value):
    return value=='journal-article' or isinstance(value,list) and 'Journal Article' in value


def audited_articles(audit):
    from collections import defaultdict
    subjects = defaultdict(set)
    candidates = defaultdict(list)
    for entry in audit['results']:
        for article in entry.get('confirmed_name_articles',[]):
            doi = doi_key(article.get('doi'))
            if (not doi or any(part in ('','.','..') for part in doi.split('/'))
                    or article.get('doi_in_local_index') is not False or not journal_kind(article.get('kind'))):
                continue
            subjects[doi].add(entry['species'])
            candidates[doi].append((entry['provider'],article))
    return [(doi,sorted(subjects[doi]),candidates[doi]) for doi in sorted(subjects)]


def _text(elm):
    return clean_narrative(''.join(elm.itertext())) if elm is not None else ''


def parse_open_xml(raw, expected_doi):
    if len(raw)>XML_MAX_BYTES or re.search(rb'<!ENTITY\s',raw,re.I):
        raise ValueError('Unsafe or oversized article XML')
    root=ET.fromstring(raw)
    for element in root.iter():
        element.tag=element.tag.rsplit('}',1)[-1]
    article=root if root.tag=='article' else root.find('.//article')
    if article is None:
        raise ValueError('JATS article element missing')
    meta=article.find('./front/article-meta')
    if meta is None:
        raise ValueError('Article metadata missing in full-text XML')
    identifiers={doi_key(_text(elm)) for elm in meta.findall('./article-id') if elm.get('pub-id-type')=='doi'}
    if expected_doi not in identifiers:
        raise ValueError('XML DOI does not match the audited article')
    license_url=None
    for license_entry in meta.findall('./permissions/license'):
        tokens=list(license_entry.attrib.values())
        tokens.extend(link.get('{http://www.w3.org/1999/xlink}href','') for link in license_entry.iter())
        tokens.extend(re.findall(r'https?://creativecommons\.org/[^\s<>]+',_text(license_entry)))
        license_url=next((value.rstrip('.,;') for value in tokens if OPEN_LICENSE.fullmatch(value.rstrip('.,;'))),None)
        if license_url:
            break
    if not license_url:
        raise ValueError('No supported open reuse license found in article XML')
    body=article.find('./body')
    if body is None:
        raise ValueError('Article body missing')
    sections=[]
    def walk(element, heading):
        title=_text(element.find('./title'))
        current=' / '.join(part for part in (heading,title) if part)
        for child in element:
            if child.tag in ('p','list','disp-quote','boxed-text','fig','table-wrap'):
                text=_text(child)
                if text:
                    sections.append({'heading':current or 'Nội dung bài báo','text':text})
            elif child.tag=='sec':
                walk(child,current)
    walk(body,'')
    if sum(len(item['text']) for item in sections)<300:
        raise ValueError('Full article body could not be extracted')
    return {'license_url':license_url,'sections':sections}


def response_json(client,url,params=None):
    response=client.get(url,params=params)
    response.raise_for_status()
    return response.json()


def retry_open(snapshot):
    """Use NCBI's full-text OAI endpoint for open-PMC articles whose first fetch failed."""
    import time

    with httpx.Client(timeout=20,follow_redirects=False,headers={'Accept':'application/xml'}) as client:
        for article in snapshot['articles']:
            pmcid=article.get('pmcid')
            if article.get('fulltext_status')!='open_xml_unavailable_or_license_unverified' or not re.fullmatch(
                r'PMC\d+',pmcid or ''
            ):
                continue
            try:
                params={'verb':'GetRecord','identifier':'oai:pubmedcentral.nih.gov:'+pmcid[3:],'metadataPrefix':'pmc'}
                with client.stream('GET',PMC_OAI,params=params) as response:
                    response.raise_for_status()
                    buffer=bytearray()
                    for chunk in response.iter_bytes():
                        buffer.extend(chunk)
                        if len(buffer)>XML_MAX_BYTES:
                            raise ValueError('Full text exceeds the size bound')
                    body=parse_open_xml(bytes(buffer),article['doi'])
                    url=str(response.url)
                article['open_fulltext']={'provider':'PubMed Central','source_url':url,**body}
                article['fulltext_status']='verified_open_license'
            except (httpx.HTTPError,ValueError,ET.ParseError) as exc:
                detail=f'HTTP {exc.response.status_code}' if isinstance(exc,httpx.HTTPStatusError) else str(exc)
                article['errors']['pmc_oai']=detail
            print(article['doi'],article['fulltext_status'],article['errors'].get('pmc_oai',''),flush=True)
            time.sleep(.4)
    return snapshot


def retrieve(item):
    doi,subjects,candidates=item
    primary,audited=max(candidates,key=lambda entry:(entry[1].get('has_abstract',False),entry[0]=='europepmc'))
    result={'doi':doi,'subjects':subjects,'title':clean_narrative(audited['title']),
            'publication_year':audited.get('year'),'journal':None,'providers':sorted({p for p,_ in candidates}),
            'abstract':None,'open_fulltext':None,'fulltext_status':'no_verified_open_jats','errors':{}}
    with httpx.Client(timeout=httpx.Timeout(15),follow_redirects=False,
                      headers={'User-Agent':'STAC-BOT/regional-literature-audit','Accept':'application/json'}) as client:
        crossref_url=f'{CROSSREF}/{quote(doi,safe="/")}'
        try:
            crossref=response_json(client,crossref_url)['message']
            if doi_key(crossref.get('DOI'))!=doi or not journal_kind(crossref.get('type')):
                raise ValueError('Crossref work type or DOI differs')
            result['journal']=next(iter(crossref.get('container-title',[])),None)
            if crossref.get('abstract'):
                result['abstract']={'provider':'Crossref','source_url':crossref_url,
                                    'text':clean_narrative(crossref['abstract'])}
            result['publisher']=crossref.get('publisher')
            result['authors']=[' '.join(filter(None,(a.get('given'),a.get('family'))))
                               for a in crossref.get('author',[])[:100] if isinstance(a,dict)]
            result['providers']=sorted(set([*result['providers'],'crossref']))
        except (httpx.HTTPError,ValueError,KeyError) as exc:
            result['errors']['crossref']=type(exc).__name__
        pub=None
        try:
            response=response_json(client,EUROPE_PMC+'/search',{'query':f'DOI:"{doi}"','format':'json',
                                                                 'resultType':'core','pageSize':5})
            matches=[p for p in response.get('resultList',{}).get('result',[]) if doi_key(p.get('doi'))==doi]
            pub=max(matches,key=lambda p:(bool(p.get('abstractText')),p.get('isOpenAccess')=='Y'),default=None)
            if pub:
                result['providers']=sorted(set([*result['providers'],'europepmc']))
                result['pmid'],result['pmcid']=pub.get('pmid'),pub.get('pmcid')
                result['publication_year']=pub.get('pubYear') or result['publication_year']
                if pub.get('abstractText'):
                    result['abstract']={'provider':'Europe PMC','text':clean_narrative(pub['abstractText']),
                        'source_url':f'https://europepmc.org/article/{pub["source"]}/{pub["id"]}'}
        except (httpx.HTTPError,ValueError,KeyError) as exc:
            result['errors']['europepmc']=type(exc).__name__
        if pub is None and primary=='europepmc':
            pub={'pmcid':audited.get('pmcid'),'isOpenAccess':audited.get('open_access_flag')}
        pmcid=(pub or {}).get('pmcid')
        if (pub or {}).get('isOpenAccess')=='Y' and isinstance(pmcid,str) and re.fullmatch(r'PMC[0-9]+',pmcid):
            result['pmcid']=pmcid
            url=f'{EUROPE_PMC}/{pmcid}/fullTextXML'
            try:
                with client.stream('GET',url,headers={'Accept':'application/xml'}) as response:
                    response.raise_for_status()
                    buffer=bytearray()
                    for chunk in response.iter_bytes():
                        buffer.extend(chunk)
                        if len(buffer)>XML_MAX_BYTES:
                            raise ValueError('Full text exceeds the size bound')
                body=parse_open_xml(bytes(buffer),doi)
                result['open_fulltext']={'provider':'Europe PMC','source_url':url,**body}
                result['fulltext_status']='verified_open_license'
            except (httpx.HTTPError,ValueError,ET.ParseError) as exc:
                result['fulltext_status']='open_xml_unavailable_or_license_unverified'
                result['errors']['fulltext']=str(exc) if isinstance(exc,ValueError) else type(exc).__name__
    if result['abstract'] and not result['abstract']['text']:
        result['abstract']=None
    print(doi,'abstract',bool(result['abstract']),result['fulltext_status'],flush=True)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    source=parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--audit',type=Path)
    source.add_argument('--retry-open-from',type=Path)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--execute',action='store_true')
    args=parser.parse_args()
    if not args.execute:
        parser.error('--execute required to fetch and stage provider responses')
    if args.output.exists():
        raise FileExistsError('Choose a new staging file')
    if args.retry_open_from:
        snapshot=json.loads(args.retry_open_from.read_text(encoding='utf-8'))
        if snapshot.get('kind')!='stac-literature-journal-v1' or len(snapshot.get('articles',[]))!=18:
            raise ValueError('Expected the audited 18-journal snapshot')
        save(args.output,retry_open(snapshot))
        return
    audit=json.loads(args.audit.read_text(encoding='utf-8'))
    articles=audited_articles(audit)
    if len(articles)!=18:
        raise ValueError(f'Expected the 18 new journal DOIs from the live audit, got {len(articles)}')
    with ThreadPoolExecutor(max_workers=4) as pool:
        records=list(pool.map(retrieve,articles))
    args.output.parent.mkdir(parents=True,exist_ok=True)
    save(args.output,{'kind':'stac-literature-journal-v1','audit_sha256':sha(args.audit),
                     'created_utc':datetime.now(timezone.utc).isoformat(),'articles':records})


if __name__=='__main__':
    main()
