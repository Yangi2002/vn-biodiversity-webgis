"""Conservative provider-to-evidence conversion and citation deduplication."""
import re
import unicodedata
from urllib.parse import unquote
from .corpus import clean_narrative
from .data import safe_source_url


def normal(value):
    return ' '.join(unicodedata.normalize('NFKC',str(value or '')).casefold().split())


def has_name(text, name):
    name=normal(name);text=normal(clean_narrative(text or ''))
    return bool(name and re.search(r'(?<!\w)'+re.escape(name)+r'(?!\w)',text))


def doi_key(value):
    value=unquote(str(value or '').strip()).casefold()
    value=re.sub(r'^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)','',value)
    return value if re.fullmatch(r'10\.\d{4,9}/[^\s<>]+',value) else None


def gbif_taxon_document(name, data, entity_id):
    if not isinstance(data,dict) or data.get('matchType')!='EXACT':
        return None
    canonical=data.get('canonicalName') or data.get('scientificName')
    key=data.get('usageKey')
    if normal(canonical)!=normal(name) or type(key) is not int or key<=0:
        return None
    return {'document_id':f'api:gbif:{key}','source_name':'GBIF API','entity_id':entity_id,
            'source_url':f'https://www.gbif.org/species/{key}','group':'external',
            'content':f"GBIF khớp {canonical}; tên kèm tác giả {data.get('scientificName') or canonical}; "
                      f"trạng thái {data.get('status') or 'chưa rõ'}; độ tin cậy {data.get('confidence','chưa rõ')}. "
                      'Cần đối chiếu taxonomy trước khi hợp nhất hồ sơ.'}


def inaturalist_taxon_document(name, taxon, entity_id):
    if not isinstance(taxon,dict) or normal(taxon.get('name'))!=normal(name):
        return None
    key=taxon.get('id')
    if type(key) is not int or key<=0:
        return None
    return {'document_id':f'api:inaturalist:{key}','source_name':'iNaturalist API','entity_id':entity_id,
            'source_url':f'https://www.inaturalist.org/taxa/{key}','group':'external',
            'content':f"iNaturalist trả hồ sơ {taxon['name']}, hạng {taxon.get('rank')}; "
                      f"tên thường gọi {taxon.get('preferred_common_name') or 'chưa rõ'}. "
                      'Đây là hồ sơ phân loại.'}


def provider_documents(source, name, response, entity_id):
    """Only exact taxon-named records; article metadata is not biological proof."""
    data=response.get('data');out=[]
    if not entity_id or not isinstance(data,dict):return out
    def article(title, abstract, doi, url, identifier, year):
        title=clean_narrative(title or '');abstract=clean_narrative(abstract or '')
        if not title or not (has_name(title,name) or has_name(abstract,name)):return
        doi=doi_key(doi);url=('https://doi.org/'+doi if doi else safe_source_url(url))
        if not url:return
        out.append({'document_id':f'api:{source}:{identifier}','entity_id':entity_id,'source_name':source,
                    'source_url':url,'doi':doi,'title':title,'group':'literature',
                    'content':f"Tài liệu có nhắc tên {name}: {title}; năm {year or 'chưa rõ'}. Đây là thông tin thư mục, không tự chứng minh đặc điểm sinh thái hay phân bố ở Việt Nam."})
    if source=='europepmc':
        for r in data.get('resultList',{}).get('result',[])[:5]:
            if isinstance(r,dict):
                ident=str(r.get('id') or '');src=str(r.get('source') or '')
                url=f'https://europepmc.org/article/{src}/{ident}' if re.fullmatch(r'[A-Za-z0-9]+',src) and re.fullmatch(r'[A-Za-z0-9]+',ident) else None
                article(r.get('title'),r.get('abstractText'),r.get('doi'),url,ident,r.get('pubYear'))
    elif source=='crossref':
        for r in data.get('message',{}).get('items',[])[:5]:
            if not isinstance(r,dict):continue
            titles=r.get('title') or [];title=titles[0] if isinstance(titles,list) and titles else ''
            years=(r.get('published') or {}).get('date-parts') or []
            year=years[0][0] if years and years[0] else None
            article(title,r.get('abstract'),r.get('DOI'),r.get('URL'),r.get('DOI'),year)
    elif source=='iucn':
        for r in data.get('assessments',[]):
            if not isinstance(r,dict) or normal(r.get('taxon_scientific_name'))!=normal(name):continue
            aid=r.get('assessment_id');url=safe_source_url(r.get('url'))
            if not aid or not url:continue
            scopes=', '.join(str(s.get('description',{}).get('en') or s.get('code') or '') for s in r.get('scopes',[]) if isinstance(s,dict)) or 'chưa rõ'
            out.append({'document_id':f'iucn:assessment:{aid}','entity_id':entity_id,'source_name':'IUCN Red List',
                        'source_url':url,'group':'conservation','assessment_id':str(aid),
                        'content':f"IUCN: {name}; phân hạng {r.get('red_list_category_code')}; tiêu chí {r.get('criteria')}; năm công bố {r.get('year_published')}; phạm vi {scopes}; latest={r.get('latest')}. Phân hạng theo phạm vi đánh giá, không mặc định là đánh giá Việt Nam."})
    return out


def deduplicate(documents):
    """Deduplicate a citation only within the same subject; preserve provenance."""
    output=[];seen={}
    for d in documents:
        entity=d.get('entity_id') or ''
        doi=doi_key(d.get('doi') or (d.get('metadata') or {}).get('doi') or d.get('source_url'))
        if doi and d.get('group')=='literature':key=('article',entity,doi)
        elif d.get('assessment_id'):key=('assessment',entity,str(d['assessment_id']))
        else:key=('text',entity,d.get('group'),normal(d.get('content')))
        if not key[-1]:continue
        ref={'source_name':d.get('source_name'),'source_url':d.get('source_url'),'document_id':d.get('document_id')}
        if key in seen:
            existing=output[seen[key]]
            if ref not in existing['provenance']:existing['provenance'].append(ref)
            continue
        row={**d,'provenance':[ref]};seen[key]=len(output);output.append(row)
    return output
