from stac_bot.corpus import entity_partition,clean_narrative


def test_entity_partition_is_stable_and_scoped_by_table():
    first=entity_partition('plant_db_vn','PLANT-VN-00001')
    assert first in {'train','validation','test'}
    assert first==entity_partition('plant_db_vn','PLANT-VN-00001')
    assert {entity_partition('plant_db_vn',str(i)) for i in range(500)}=={'train','validation','test'}


def test_narrative_filters_credentials_and_removes_markup():
    assert clean_narrative('<p>Cây mọc trong rừng.</p><script>bad()</script>')=='Cây mọc trong rừng.'
    assert not clean_narrative('Liên hệ researcher@example.org để xem dữ liệu')
    assert not clean_narrative('api_key=secret')
