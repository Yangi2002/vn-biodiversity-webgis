"""Read validated occurrence or rectangle context for Assistant follow-up questions."""
from datetime import date
import re
from typing import Annotated, Literal

import psycopg
from psycopg import sql
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .assistant_context import requested_month, requested_period
from .data import safe_source_url, settings
from .gee_spatial import occurrence_coverage


class MapPeriod(BaseModel):
    model_config = ConfigDict(extra='forbid')
    start: date
    end: date

    @model_validator(mode='after')
    def validate_period(self):
        if self.end <= self.start or (self.end-self.start).days > 366:
            raise ValueError('Kỳ bản đồ phải có ngày kết thúc hợp lệ và tối đa một năm')
        return self


class SelectionBase(BaseModel):
    model_config = ConfigDict(extra='forbid')
    period: MapPeriod | None = None


class PointSelection(SelectionBase):
    kind: Literal['point']
    occurrence_key: Annotated[str, Field(pattern=r'^\d{1,24}$')]


class AreaSelection(SelectionBase):
    kind: Literal['area']
    south: Annotated[float, Field(ge=-90, le=90)]
    north: Annotated[float, Field(ge=-90, le=90)]
    west: Annotated[float, Field(ge=-180, le=180)]
    east: Annotated[float, Field(ge=-180, le=180)]

    @model_validator(mode='after')
    def validate_extent(self):
        if not (0 < self.north - self.south <= 5 and 0 < self.east - self.west <= 5):
            raise ValueError('Vùng chọn phải rộng tối đa 5 độ theo mỗi chiều')
        return self


MapSelection = Annotated[PointSelection | AreaSelection, Field(discriminator='kind')]


def month_of(day):
    return date(day.year, day.month, 1), date(day.year + (day.month == 12), day.month % 12 + 1, 1)


def observation_day(value):
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def requests_linked_regions(question):
    if re.search(r'\b(?:trong|ở|tại|cho)\s+(?:vùng khoanh|vùng (?:đã chọn|này|đó)|điểm (?:đã chọn|này|đó))\b', question, re.I):
        return False
    return bool(re.search(r'\bvùng\s+(?:đo\s+)?GEE\s+(?:liên kết|gắn)\s+(?:với\s+)?(?:các\s+)?(?:điểm\s+)?ghi nhận\b'
                          r'|\bquanh\s+các\s+điểm\s+ghi nhận\b', question, re.I))


def requests_latest_period(question):
    return bool(re.search(r'\b(?:kỳ|tháng|dữ liệu|số liệu)\s+(?:gần nhất|mới nhất)\b', question, re.I))


def load_map_context(selection, species, question):
    if not species or species.get('status') != 'found':
        raise ValueError('Cần chọn bản đồ của một loài trước khi hỏi về điểm hoặc vùng.')
    table, species_id = species['id'].split(':', 1)
    species_name = species.get('common_name') or species.get('scientific_name')
    first, last = requested_period(question)
    period_basis = 'question' if first else 'latest_available'
    month = requested_month(question) if not first else None
    if not first and not month and selection.period and not requests_latest_period(question):
        first, last = selection.period.start, selection.period.end
        period_basis = 'conversation'
    dsn, schema = settings()
    with psycopg.connect(dsn, connect_timeout=7, options='-c default_transaction_read_only=on') as conn:
        conn.execute("SET LOCAL statement_timeout = '10s'")
        ident = sql.Identifier(schema)
        matches = sql.SQL('''
            FROM {schema}.species_gbif_occurrence_matches m
            JOIN {schema}.gbif_occurrences o USING (gbif_occurrence_key)
            WHERE m.source_table=%s AND m.species_id=%s
              AND upper(o.source_payload::jsonb->>'countryCode')='VN'
              AND o.latitude BETWEEN -90 AND 90 AND o.longitude BETWEEN -180 AND 180
              AND NOT coalesce(o.has_geospatial_issue,false)
        ''').format(schema=ident)
        if isinstance(selection, PointSelection):
            query = sql.SQL('SELECT o.observed_date,o.occurrence_url ') + matches + sql.SQL(
                ' AND o.gbif_occurrence_key::text=%s LIMIT 1')
            point = conn.execute(query, (table, species_id, selection.occurrence_key)).fetchone()
            if not point:
                raise ValueError('Điểm này không thuộc các ghi nhận tại Việt Nam của loài đã chọn.')
            observed, url = point
            observed = observation_day(observed)
            if observed and not first and not month and re.search(
                    r'\b(?:(?:tháng|kỳ|lúc)\s+ghi nhận|khi\s+(?:được\s+)?ghi nhận)\b', question, re.I):
                first, last = month_of(observed)
                period_basis = 'occurrence_month'
            coverage = occurrence_coverage(conn, schema, table, species_id, selection.occurrence_key)
            regions = coverage['gee_regions'][:24]
            observed_text = f'ngày {observed.isoformat()}' if observed else 'chưa rõ ngày quan sát'
            text = f'{species_name} được ghi nhận tại điểm GBIF {selection.occurrence_key}, {observed_text}.'
            context = {'kind': 'point', 'observed_date': observed.isoformat() if observed else None,
                       'occurrence_count': 1, 'occurrence_key': selection.occurrence_key,
                       'anchor_regions': coverage['anchor_regions']}
            evidence = {'document_id': f'map:gbif:{selection.occurrence_key}', 'title': 'Điểm ghi nhận GBIF',
                        'source_name': 'GBIF', 'source_url': safe_source_url(url)}
        else:
            count_query = sql.SQL('SELECT count(DISTINCT o.gbif_occurrence_key) ') + matches + sql.SQL('''
                AND o.latitude BETWEEN %s AND %s AND o.longitude BETWEEN %s AND %s
                AND (%s::text IS NULL OR (
                    o.observed_date ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}($|T| )'
                    AND left(o.observed_date,10) >= %s::text AND left(o.observed_date,10) < %s::text
                ))
            ''')
            count = conn.execute(count_query, (table, species_id, selection.south, selection.north,
                                               selection.west, selection.east, str(first) if first else None,
                                               str(first) if first else None, str(last) if last else None)).fetchone()[0]
            region_query = sql.SQL('''
                SELECT r.region_key FROM {schema}.gee_regions r
                JOIN {schema}.gee_boundaries b ON b.boundary_sha256=r.boundary_sha256
                WHERE b.country_code='VN' AND ST_Intersects(r.aoi_geom, ST_MakeEnvelope(%s,%s,%s,%s,4326))
                ORDER BY r.region_key LIMIT 24
            ''').format(schema=ident)
            regions = [key for key, in conn.execute(
                region_query, (selection.west, selection.south, selection.east, selection.north)
            ).fetchall()]
            when = f' từ {first.isoformat()} đến trước {last.isoformat()}' if first else ''
            text = (f'Trong vùng khoanh{when}, WebGIS lưu {count} bản ghi GBIF của {species_name} tại Việt Nam. '
                    'Đây là số bản ghi trong kho dữ liệu.')
            context = {'kind': 'area', 'observed_date': None, 'occurrence_count': count}
            evidence = {'document_id': f"map:area:{species['id']}", 'title': 'Ghi nhận GBIF trong vùng khoanh',
                        'source_name': 'GBIF / WebGIS', 'source_url': None}
    evidence.update(content=text, entity_id='species:' + species['id'], group='occurrence')
    context.update(period_start=first.isoformat() if first else None,
                   period_end=last.isoformat() if last else None, period_basis=period_basis)
    return context, evidence, regions
