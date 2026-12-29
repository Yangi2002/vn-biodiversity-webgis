"""Resolve assistant media and environmental context from the selected species."""
from datetime import date
import re
from urllib.parse import quote

import psycopg
from psycopg import sql
from .data import settings

VARIABLES = {
    'air_temperature_c': ('Nhiệt độ không khí', '°C'),
    'soil_temperature_0_7cm_c': ('Nhiệt độ đất 0–7 cm', '°C'),
    'soil_water_0_7cm': ('Độ ẩm thể tích của đất 0–7 cm', 'm³/m³'),
    'relative_humidity_pct': ('Độ ẩm tương đối không khí', '%'),
    'precipitation_mm': ('Lượng mưa', 'mm'),
    'observed_precipitation_mm': ('Lượng mưa quan trắc', 'mm'),
    'ndvi': ('Chỉ số NDVI', ''),
    'fraction_trees': ('Tỷ lệ lớp cây thân gỗ trong các pixel phân loại đủ tin cậy', '%'),
    'fraction_water': ('Tỷ lệ lớp mặt nước trong các pixel phân loại đủ tin cậy', '%'),
    'fraction_flooded_vegetation': ('Tỷ lệ lớp thực vật ngập nước trong các pixel phân loại đủ tin cậy', '%'),
    'lst_day_c': ('Nhiệt độ bề mặt ban ngày', '°C'),
    'lst_night_c': ('Nhiệt độ bề mặt ban đêm', '°C'),
}


def environmental_intent(question):
    query = question.casefold()
    variables = []
    if 'nhiệt độ bề mặt' in query:
        if 'ban đêm' not in query or 'ban ngày' in query:
            variables.append('lst_day_c')
        if 'ban ngày' not in query or 'ban đêm' in query:
            variables.append('lst_night_c')
    elif 'nhiệt độ' in query:
        variables.append('soil_temperature_0_7cm_c' if 'nhiệt độ đất' in query else 'air_temperature_c')
    if 'độ ẩm' in query:
        variables.append('soil_water_0_7cm' if 'độ ẩm đất' in query else 'relative_humidity_pct')
    if 'lượng mưa' in query:
        variables.extend(('precipitation_mm', 'observed_precipitation_mm'))
    if re.search(r'\b(?:ndvi|nvdi)\b', query):
        variables.append('ndvi')
    if any(term in query for term in ('cây thân gỗ', 'độ phủ rừng', 'lớp phủ', 'mật độ rừng')):
        variables.append('fraction_trees')
    if any(term in query for term in ('mặt nước', 'lớp phủ', 'mật độ nước')):
        variables.append('fraction_water')
    if 'thực vật ngập nước' in query:
        variables.append('fraction_flooded_vegetation')
    if not variables and re.search(r'môi trường|khí hậu|điều kiện (?:sống|sinh trưởng)|phát triển tốt|sinh trưởng',query):
        variables.extend(('air_temperature_c','soil_water_0_7cm','ndvi','observed_precipitation_mm'))
    return variables


def mentions_gee(question):
    return bool(re.search(r'\b(?:gee|google\s+earth\s+engine)\b', question, re.I))


def requested_period(question):
    month = re.search(r'\btháng\s+(\d{1,2})(?:\s+năm\s+|[ /-]+)(20\d{2})\b', question, re.I)
    if month:
        m, y = map(int, month.groups())
        if not 1 <= m <= 12:
            raise ValueError('Tháng phải từ 1 đến 12')
        return date(y, m, 1), date(y + (m == 12), m % 12 + 1, 1)
    year = re.search(r'\b(?:năm|trong|vào)\s+(20\d{2})\b', question, re.I)
    if not year and environmental_intent(question):
        year = re.search(r'(?<![\w./-])(20\d{2})(?![\w./-])', question)
    if year:
        y = int(year[1])
        return date(y, 1, 1), date(y + 1, 1, 1)
    return None, None


def requested_month(question):
    """A month without a year searches that month across the stored years."""
    match = re.search(r'\btháng\s+(\d{1,2})\b', question, re.I)
    if not match:
        return None
    month = int(match[1])
    if not 1 <= month <= 12:
        raise ValueError('Tháng phải từ 1 đến 12')
    return month


def species_presentation(species, occurrences, *, include_media=True):
    if not species or species.get('status') != 'found':
        return None, []
    table, species_id = species['id'].split(':', 1)
    from .retrieval import SPECIES_TABLES
    if table not in SPECIES_TABLES:
        return None, []
    route = f'/species/{quote(table, safe="")}/{quote(species_id, safe="")}'
    profile = {'url': route, 'table': table, 'species_id': species_id,
               'name': species.get('common_name'), 'scientific_name': species.get('scientific_name'),
               'occurrence_count': len(occurrences), 'has_occurrences': bool(occurrences)}
    if not include_media:
        return profile, []
    dsn, schema = settings()
    with psycopg.connect(dsn, connect_timeout=7, options='-c default_transaction_read_only=on') as conn:
        stmt = sql.SQL('''SELECT image_order, attribution, license, route
            FROM (
                SELECT image_order, attribution, license, 'images' AS route, 1 AS rank
                FROM {}.species_images WHERE source_table=%s AND species_id=%s AND octet_length(image_data)>0
                UNION ALL
                SELECT image_order, author, NULL, 'showpic-images', 2
                FROM {}.species_showpic_metadata WHERE source_table=%s AND species_id=%s
                AND octet_length(image_data)>0
            ) images ORDER BY rank,image_order LIMIT 1''').format(sql.Identifier(schema), sql.Identifier(schema))
        image = conn.execute(stmt, (table, species_id, table, species_id)).fetchone()
    if not image:
        return profile, []
    order, creator, license_name, image_route = image
    return profile, [{'url': f'/api{route}/{image_route}/{order}', 'type': 'image', 'source_number': None,
                      'creator': creator, 'license': license_name}]


def environmental_context(question, bundle, start=None, end=None, *, map_scope=None, place_scope=None, region_key=None):
    """Prefer measurements at linked areas, then label any nearby context separately."""
    variables = environmental_intent(question)
    if not variables:
        return None, []
    engine = ' GEE' if mentions_gee(question) else ''
    if start and end:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
    else:
        first, last = requested_period(question)
    links = bundle.get('linked_regions') or {}
    regions = links.get('gee_regions', [])
    anchors = links.get('anchor_regions', [])
    # A named protected area needs a verified region relation; never replace it with another region.
    if bundle.get('areas'):
        regions = []
    if place_scope:
        regions = place_scope['gee_regions']
        anchors = place_scope.get('anchor_regions', [])
    if region_key:
        regions = [region_key]
    if map_scope:
        selection, regions = map_scope
        anchors = selection.get('anchor_regions', [])
        first = date.fromisoformat(selection['period_start']) if selection['period_start'] else None
        last = date.fromisoformat(selection['period_end']) if selection['period_end'] else None
    month = requested_month(question) if first is None else None
    values = []
    region_labels = {}
    capped = False
    if regions:
        dsn, schema = settings()
        with psycopg.connect(dsn, connect_timeout=7, options='-c default_transaction_read_only=on') as conn:
            conn.execute("SET LOCAL statement_timeout = '10s'")
            query = sql.SQL('''SELECT region_key, variable, value, unit, period_start, period_end, source_id, catalog_url,
                       availability, spatial_support, run_id, evidence_id
                FROM (
                    SELECT e.*, row_number() OVER (
                        PARTITION BY e.region_key, e.variable, e.source_id
                        ORDER BY e.period_end DESC, e.period_start DESC,
                                 CASE WHEN e.availability='available' THEN 0 ELSE 1 END, e.evidence_id
                    ) AS position
                    FROM {}.gee_environmental_values e
                    JOIN {}.gee_regions r USING(region_key)
                    JOIN {}.gee_boundaries b ON b.boundary_sha256=r.boundary_sha256
                    WHERE e.region_key=ANY(%s) AND e.variable=ANY(%s) AND b.country_code='VN'
                      AND e.static_reference IS FALSE AND e.value IS NOT NULL
                      AND e.availability IN ('available','available_point_sample')
                      AND (e.availability='available' OR e.region_key=ANY(%s))
                      AND e.period_start IS NOT NULL AND e.period_end IS NOT NULL
                      AND (%s::date IS NULL OR (e.period_start >= %s::date AND e.period_end <= %s::date))
                      AND (%s::int IS NULL OR EXTRACT(MONTH FROM e.period_start)=%s::int)
                ) ranked WHERE position=1
                ORDER BY row_number() OVER (PARTITION BY variable ORDER BY period_end DESC, region_key, source_id),
                         period_end DESC, region_key, variable, source_id LIMIT 25''').format(
                *(sql.Identifier(schema) for _ in range(3)))
            measured = conn.execute(query, (regions, variables, anchors, first, first, last, month, month)).fetchall()
        capped = len(measured) > 24
        for record in measured[:24]:
            region = record[0]
            label_prefix = f'Vùng đo{engine} giao vùng khoanh' if map_scope and selection['kind']=='area' else 'Vùng ghi nhận'
            label = region_labels.setdefault(region, f'{label_prefix} {len(region_labels)+1}')
            value = measurement_record(record, label)
            if value:
                relation = 'selected_region' if region_key else 'area_intersection' if map_scope and selection['kind']=='area' else (
                    'place_region' if place_scope and place_scope.get('kind') != 'reserve' else 'covered')
                value['match_type'] = relation
                values.append(value)
    species = bundle.get('species') or {}
    can_use_nearby = (species.get('status') == 'found' and species.get('id') and not place_scope and not region_key
                      and not bundle.get('areas') and (selection['kind'] == 'point' if map_scope else links.get('coordinate_count')))
    missing_variables = [name for name in variables if not any(row['variable'] == name for row in values)]
    if can_use_nearby and missing_variables:
        from .gee_spatial import NEARBY_LIMIT_M, nearby_measurements

        table, species_id = species['id'].split(':', 1)
        occurrence_key = selection.get('occurrence_key') if map_scope else None
        nearby = nearby_measurements(table, species_id, missing_variables, first, last, occurrence_key,
                                     **({'month': month} if month else {}))
        nearby_labels = {}
        nearby_values = []
        for row in nearby:
            *record, distance = row
            label = nearby_labels.setdefault(record[0], f'Vùng đo{engine} lân cận {len(nearby_labels)+1}')
            value = measurement_record(record, label)
            if value:
                nearby_values.append({**value, 'match_type': 'nearby', 'distance_m': min(NEARBY_LIMIT_M, max(1, round(distance)))})
        capped = capped or len(values) + len(nearby_values) > 24
        values = values[:24-len(nearby_values)] + nearby_values
    found = {row['variable'] for row in values}
    missing = [VARIABLES[name][0] for name in variables if name not in found]
    period = f' từ {first.isoformat()} đến trước {last.isoformat()}' if first else f' trong tháng {month}' if month else ''
    messages = []
    if engine and not map_scope and not place_scope and not bundle.get('areas') and links.get('coordinate_count'):
        messages.append(
            f'{links["covered_count"]}/{links["coordinate_count"]} điểm ghi nhận có tọa độ hợp lệ '
            f'nằm trong các vùng đo{engine} đã nạp.'
        )
    if any(row.get('match_type') != 'nearby' for row in values):
        if map_scope and selection['kind']=='area':
            messages.append(f'Số liệu{period} lấy từ các vùng đo{engine} giao với vùng khoanh.')
        elif region_key:
            messages.append(f'Số liệu{period} lấy từ vùng đo{engine} được chọn.')
        elif place_scope:
            messages.append(f'Số liệu{period} lấy tại các vùng đo{engine} đã liên kết với {place_scope["label"]}.')
        else:
            messages.append(f'Số liệu{period} lấy tại vùng đo{engine} chứa điểm ghi nhận của loài.')
    if any(row.get('match_type') == 'nearby' for row in values):
        messages.append(f'Vùng đo{engine} lân cận cách điểm ghi nhận tối đa {NEARBY_LIMIT_M} m tính đến ranh vùng đo. '
                        'Đây là giá trị tham chiếu tại vùng đo lân cận, có thể khác điều kiện tại điểm ghi nhận.')
    if missing:
        if map_scope:
            scope_label = ' cho điểm đã chọn' if selection['kind']=='point' else ' cho vùng khoanh'
        else:
            scope_label = (f' cho {place_scope["label"]}' if place_scope else f' cho vùng đo{engine} đã chọn' if region_key
                           else ' theo vùng ghi nhận của loài')
        messages.append(f'Kho chưa có số đo{engine} về {", ".join(label.lower() for label in missing)}{scope_label}{period}.')
        if (first or month) and regions:
            from .gee_spatial import measurement_coverage

            coverage = measurement_coverage(regions, anchors, missing_variables)
            for variable, available_start, available_end in coverage:
                messages.append(f'Trong cùng phạm vi, kỳ {VARIABLES[variable][0].lower()} cũ nhất bắt đầu '
                                f'{available_start.isoformat()} và kỳ mới nhất kết thúc trước {available_end.isoformat()}.')
    if values:
        messages.append('Số liệu mô tả bối cảnh môi trường tại nơi đo trong kỳ được ghi rõ.')
        if not first:
            messages.append('Đã chọn kỳ gần nhất có số liệu cho từng nguồn và vùng'
                            + (f' trong tháng {month}.' if month else '.'))
    if any(row['source_name'] == 'era5_land_hourly_rh' for row in values):
        messages.append('Độ ẩm tương đối ở độ cao 2 m được tính từ ERA5-Land theo ô lưới khoảng 11 km.')
    if capped:
        messages.append('Câu trả lời hiển thị tối đa 24 số đo. Chọn từng điểm trên bản đồ để xem số liệu thuộc điểm đó.')
    return {'message': '\n\n'.join(messages), 'missing': missing}, values


def measurement_record(record, label):
    from .cleaning import physical_issue
    from .data import safe_source_url

    region, variable, value, unit, first, last, source, url, availability, support, run, evidence = record
    if (variable not in VARIABLES or availability not in ('available', 'available_point_sample')
            or value is None or not first or not last or physical_issue(variable, value, unit)):
        return None
    numeric = float(value)
    if variable.startswith('fraction_'):
        if not 0 <= numeric <= 1:
            return None
        numeric *= 100
    return {'region_label': label, 'region_key': region, 'variable': variable, 'label': VARIABLES[variable][0],
            'value': numeric, 'unit': VARIABLES[variable][1], 'period_start': first.isoformat(),
            'period_end': last.isoformat(), 'source_name': source, 'source_url': safe_source_url(url),
            'availability': availability, 'spatial_support': support, 'run_id': str(run), 'evidence_id': str(evidence)}


def measurement_evidence(metrics, scope_kind=None, *, show_engine=True):
    engine = ' GEE' if show_engine else ''
    measurements = {}
    for metric in metrics:
        key = (metric['variable'], metric['label'], metric['unit'], metric['period_start'], metric['period_end'],
               metric['source_name'], metric['source_url'], metric.get('availability'), metric.get('spatial_support'),
               metric.get('distance_m') if metric.get('match_type') == 'nearby' else None)
        measurements.setdefault(key, []).append(metric)

    documents = []
    # Reserve one slot per requested variable before additional source/period variants.
    unique = list(dict.fromkeys(key[0] for key in measurements))
    first_keys = [next(key for key in measurements if key[0] == variable) for variable in unique]
    keys = first_keys + [key for key in measurements if key not in first_keys]
    for index, (variable, label, unit, first, last, source, url, availability, support, distance) in enumerate(keys[:4]):
        records = measurements[keys[index]]
        values = [record['value'] for record in records]
        low = format(min(values), '.4g').replace('.', ',')
        high = format(max(values), '.4g').replace('.', ',')
        value = low if low == high else f'{low}–{high}'
        reading = f'{value} {unit}'.strip()
        if distance is not None:
            scope = f'Tại vùng đo{engine} lân cận, cách điểm ghi nhận gần nhất khoảng {distance} m'
            if source == 'era5_land_hourly_rh':
                label += ' ở độ cao 2 m'
        elif source == 'era5_land_hourly_rh':
            scope = 'Tại ô lưới ERA5-Land chứa điểm ghi nhận' if len(records)==1 else 'Tại các ô lưới ERA5-Land chứa điểm ghi nhận'
            label += ' ở độ cao 2 m'
        elif availability == 'available_point_sample':
            scope = f'Tại điểm lấy mẫu{engine}' if len(records)==1 else f'Tại các điểm lấy mẫu{engine}'
        elif scope_kind == 'reserve':
            scope = f'Trong vùng đo{engine} chứa điểm ghi nhận ở khu bảo tồn'
        elif scope_kind == 'area':
            scope = f'Trong vùng đo{engine} giao với vùng khoanh' if not show_engine else 'Trong vùng GEE giao với vùng khoanh'
        else:
            scope = 'Tại vùng GEE liên kết với ghi nhận' if show_engine else 'Tại vùng đo liên kết với điểm ghi nhận'
        documents.append({'document_id': f'map:measurement:{source}:{index}', 'group': 'environment',
                          'title': f'{label} · {source}', 'source_name': source, 'source_url': url,
                          'variable_key': variable, 'measurement_records': records,
                          'content': f'{scope}, {label.casefold()} ghi nhận {reading} từ {first} đến trước {last}.'})
    return documents
