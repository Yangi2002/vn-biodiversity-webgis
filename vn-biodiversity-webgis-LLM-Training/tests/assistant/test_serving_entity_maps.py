from biodiversity_ai.assistant.entity_matching import mentions, resolve_entities
from biodiversity_ai.assistant.occurrence_maps import feature_collection, valid_point
from biodiversity_ai.assistant.occurrence_tools import wants_coordinates


def test_hong_is_not_part_of_thong_or_khong():
    assert not mentions('cho thông tin về loài Bướm phượng cam', 'Hông')
    assert not mentions('không có thông tin', 'Hông')
    assert mentions('cho thông tin cây Hông?', 'Hông')


def test_resolution_does_not_fill_with_unrelated_species():
    rows = [('butterfly', {'vietnamese_name': 'Bướm phượng cam'}),
            ('tree', {'vietnamese_name': 'Hông'})]
    assert resolve_entities('cho thông tin Bướm phượng cam?', rows) == ['butterfly']
    assert resolve_entities('cho tiếp thông tin?', rows) == []


def test_ambiguous_entities_remain_ambiguous():
    rows = [('one', {'vietnamese_name': 'Báo gấm'}),
            ('two', {'vietnamese_name': 'Báo gấm'})]
    assert len(resolve_entities('Báo gấm', rows)) == 2


def test_geojson_uses_longitude_first_and_rejects_invalid_coordinates():
    assert not valid_point(float('nan'), 106)
    assert not valid_point(91, 106)
    assert not valid_point(True, 106)
    result = feature_collection([{'latitude': 10, 'longitude': 106, 'occurrence_id': '1'},
                                 {'latitude': None, 'longitude': 106}])
    assert len(result['features']) == 1
    assert result['features'][0]['geometry']['coordinates'] == [106, 10]


def test_coordinates_are_a_separate_intent():
    assert wants_coordinates('cho tọa độ Ba gạc vân nam')
    assert not wants_coordinates('cho đặc điểm Ba gạc vân nam')
