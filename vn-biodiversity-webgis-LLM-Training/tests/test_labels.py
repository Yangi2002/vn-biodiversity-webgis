from stac_bot.labels import candidate
from stac_bot.train import validate_sft
import pytest


def test_only_structured_category_is_used_and_candidate_is_not_autoapproved():
    row=candidate('123','A species ex Kerr','VU',None,2015,'https://example.org/species')
    assert row['evidence'][0]['content']=='Phân hạng trong hồ sơ Sách đỏ Việt Nam của A species ex Kerr: VU.'
    assert row['approved'] is False and row['human_reviewed'] is False
    with pytest.raises(ValueError):validate_sft(row)
    assert candidate('123','A species ex Kerr','ex Kerr',None,2015,'https://example.org/species') is None
