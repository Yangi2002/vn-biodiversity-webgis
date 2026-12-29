"""Conservative source cleaning: retain scientific extremes, reject impossible values."""
import re,unicodedata,math


def strip_noise(text):
    text=unicodedata.normalize('NFC',text)
    text=re.sub(r'[\u200b\ufeff]', '', text)
    for marker in ('Documentation and reference sources','Tin mới cập nhật','Bài viết liên quan','Related posts'):
        match=re.search(re.escape(marker),text,re.I)
        if match:text=text[:match.start()]
    return ' '.join(text.split())


def field_text(text,field):
    text=strip_noise(text)
    # Known scraped section boundaries; do not fold the following section into morphology.
    boundaries={'dac_diem_nhan_dang':r'Sinh học,? sinh thái|Phân bố|Tình trạng bảo tồn',
                'phan_bo':r'Môi trường sống|Tình trạng bảo tồn|Giá trị sử dụng'}
    pattern=boundaries.get(field)
    if pattern:
        match=re.search(pattern,text,re.I)
        if match and match.start()>0:text=text[:match.start()].strip()
    return text


def physical_issue(variable,value,unit=''):
    if value is None:return None  # Missing is not a numerical outlier.
    try:number=float(value)
    except (ValueError,TypeError):return 'non_numeric_value'
    if not math.isfinite(number):return 'non_finite_value'
    key=str(variable).casefold();unit=str(unit).casefold()
    if ('ndvi' in key or 'ndwi' in key) and not -1<=number<=1:return 'index_outside_physical_range'
    if ('probability' in key or key.endswith('_fraction')) and not 0<=number<=1:return 'fraction_outside_physical_range'
    if ('precipitation' in key or 'rainfall' in key) and number<0:return 'negative_precipitation_requires_review'
    if ('temperature' in key or 'lst' in key) and unit in {'k','kelvin'} and number<0:return 'negative_absolute_temperature'
    return None


def conservation_sources(labels,records,redlist):
    """A shared vocabulary's canonical_url cannot substantiate a species assessment."""
    accepted=[];rejected=[];fields={r['field']:r for r in records}
    for label in labels:
        reason=None;field=label.get('source_field');category=label.get('category');criteria=label.get('criteria') or ''
        record=fields.get(field)
        if category not in {'EX','EW','CR','EN','VU','NT','LC','DD','NE'}:reason='not_a_species_assessment'
        elif criteria and not re.fullmatch(r'[A-E][0-9a-e+().; ,\-]*',criteria):reason='malformed_criteria'
        elif record is None:reason='source_field_not_independently_verified_use_linked_profile'
        elif not re.search(r'(?<![A-Za-z])'+category+r'(?![A-Za-z])',record['content']):reason='category_not_in_source_field'
        if reason:rejected.append({'source_field':field,'category':category,'reason':reason});continue
        accepted.append({**label,'source_url':record.get('source_url'),
                         'source_url_basis':'selected species narrative field; shared term URL excluded'})
    return accepted,rejected
