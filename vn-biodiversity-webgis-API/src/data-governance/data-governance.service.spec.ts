import { BadRequestException } from '@nestjs/common';
import { describe, expect, it, jest } from '@jest/globals';
import type { DataGovernanceRepository } from './data-governance.repository';
import { DataGovernanceService } from './data-governance.service';

describe('Review groups', () => {
  const id = 'f0cd5a1b-96c5-4fb4-81f8-adf942ec88ea';
  const review = jest.fn<DataGovernanceRepository['review']>();
  const service = new DataGovernanceService({ review } as unknown as DataGovernanceRepository);

  it('rejects duplicate IDs, empty groups and missing reasons before writing', () => {
    for (const ids of [[], [id, id.toUpperCase()], ['invalid'], Array(101).fill(id)]) {
      expect(() => service.review(id, { ids, decision: 'approved' })).toThrow(BadRequestException);
    }
    expect(() => service.review(id, { ids: [id], decision: 'rejected', note: ' ' })).toThrow(BadRequestException);
    expect(review).not.toHaveBeenCalled();
  });

  it('sends one review for the entire group', () => {
    const ids = [id, '30b9f75d-60fb-4d0f-a3dd-e539675e128c'];
    service.review(id, { ids, decision: 'approved', note: '  Hợp lệ  ' });
    expect(review).toHaveBeenCalledWith(id, ids, 'approved', 'Hợp lệ');
  });
});
