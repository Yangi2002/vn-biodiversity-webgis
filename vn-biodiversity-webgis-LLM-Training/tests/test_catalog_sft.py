from stac_bot import catalog_sft
from stac_bot.sft_training import generation_validation


def test_geographically_close_regions_with_conflicting_split_roles_are_retained_only_for_rag():
    existing = {'a': ('train', 'old-a'), 'c': ('validation', 'old-c')}
    result = catalog_sft.spatial_groups({'a', 'b', 'c', 'd'}, [('a', 'b'), ('b', 'c')], existing)
    assert result['a'] == result['b'] == result['c']
    assert result['a'][0] is None
    assert result['d'][0] in ('train', 'validation', 'test')


def test_training_prunes_shared_taxon_and_source_values_across_partitions():
    def row(eid, taxon, part, content):
        return {'example_id': eid, 'entity_id':eid, 'source_keys': ['taxon:'+taxon],
                'catalog_group':'plant_db_vn', 'partition':part, 'evidence':[{'content':content}]}

    splits = catalog_sft.split_rows([
        row('a','same-name','train','A'),
        row('b','same-name','test','B'),
        row('c','taxon-c','train','Repeated sentence.'),
        row('d','taxon-d','test','repeated  sentence.'),
        row('e','taxon-e','train','Unrelated evidence.'),
    ])
    assert [r['example_id'] for rows in splits.values() for r in rows] == ['e']


def test_environment_is_represented_in_the_frozen_catalog_validation():
    rows = [{'entity_id':str(i), 'example_id':str(i), 'catalog_group':'plant_db_vn',
             'kind':'catalog_environment' if i<3 else 'catalog_identity'} for i in range(30)]
    selected,_ = generation_validation(rows,12)
    assert len(selected)==12
    assert sum(r['kind']=='catalog_environment' for _,r in selected)==3
    assert len({r['example_id'] for _,r in selected})==12
def test_species_measurements_prefer_direct_and_exclude_other_anchors():
    from datetime import date
    from stac_bot.grounding_data import species_measurement_options

    first, last = date(2024, 1, 1), date(2024, 2, 1)

    def record(region, variable, availability='available', support='original_aoi_reduction'):
        return (region, variable, 0.48, '', first, last, 'provider', 'https://example.org/source',
                availability, support, 'run', f'{region}:{variable}')

    entity = 'plant_db_vn:1'
    exact = [('plant_db_vn', '1', 'inside', 1, False)]
    near = [('plant_db_vn', '1', 'near', 125.4)]
    values = [record('inside', 'air_temperature_c'), record('near', 'air_temperature_c'), record('near', 'ndvi'),
              record('near', 'relative_humidity_pct', 'available_point_sample', 'native_grid_pixel_at_occurrence')]
    options = species_measurement_options(([], exact, values, []), near)[entity]
    assert [row['region_key'] for row in options['air_temperature_c']] == ['inside']
    assert options['ndvi'][0]['match_type'] == 'nearby' and options['ndvi'][0]['distance_m'] == 125
    assert 'relative_humidity_pct' not in options

